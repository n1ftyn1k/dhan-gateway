"""
Instrument master for dhan-gateway.

Resolves an underlying symbol (index or F&O stock) to the security ID, exchange
segment and instrument type that Dhan's option-chain and charts APIs expect.
The data comes from Dhan's public detailed scrip master CSV, downloaded at most
once per local day, reduced to a few hundred rows and cached as a small JSON
file in the data directory. With no download and no cache the four indices the
gateway has always supported keep working.
"""

import codecs
import csv
import difflib
import json
import logging
import os
import re
import threading
import time
from dataclasses import dataclass
from datetime import date, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Callable, Dict, Iterable, Iterator, List, Optional, Tuple
from zoneinfo import ZoneInfo

import requests

from dhan_gateway.config import get_config

logger = logging.getLogger(__name__)
config = get_config()

INDEX = 'index'
STOCK = 'stock'

REQUIRED_COLUMNS = ('EXCH_ID', 'SECURITY_ID', 'INSTRUMENT', 'UNDERLYING_SECURITY_ID',
                    'UNDERLYING_SYMBOL', 'DISPLAY_NAME')
CACHE_VERSION = 1
CONNECT_TIMEOUT = 10
READ_TIMEOUT = 30
DOWNLOAD_DEADLINE_SECONDS = 60
# After a failed download, wait this long before trying again
RETRY_SECONDS = 900
# A file last modified before today may be yesterday's (Dhan publishes in the
# morning, and not on holidays): look once more this much later, then accept it
STALE_RETRY_SECONDS = 3 * 3600
# With nothing loaded yet, a lookup waits at most this long for another thread's load
COLD_START_WAIT_SECONDS = 15
# A real list has about 190 indices and 200 F&O stocks; less than this is a broken file
MIN_INDICES = 20
MIN_STOCKS = 1

# Names people use that match neither Dhan's index symbol nor its display name.
# Keys are normalised (see _key). SENSEX50 is what Dhan's own option rows call SNSX50.
ALIASES = {
    'NIFTY50': 'NIFTY',
    'NIFTYBANK': 'BANKNIFTY',
    'SENSEX50': 'SNSX50',
}


class InstrumentError(Exception):
    """The instrument list could not be downloaded or parsed."""


@dataclass(frozen=True)
class Instrument:
    """One resolvable underlying."""

    symbol: str
    name: str
    type: str  # INDEX or STOCK
    exchange: str
    security_id: str
    has_options: bool

    @property
    def segment(self) -> str:
        """Exchange segment of the underlying itself, as sent in UnderlyingSeg / exchangeSegment."""
        return 'IDX_I' if self.type == INDEX else f'{self.exchange}_EQ'

    @property
    def instrument(self) -> str:
        return 'INDEX' if self.type == INDEX else 'EQUITY'

    def to_dict(self) -> Dict[str, object]:
        return {
            'symbol': self.symbol,
            'name': self.name,
            'type': self.type,
            'exchange': self.exchange,
            'security_id': self.security_id,
            'segment': self.segment,
            'instrument': self.instrument,
            'has_options': self.has_options,
        }


# Used when the list cannot be downloaded and no cached copy exists
FALLBACK = (
    Instrument('NIFTY', 'Nifty 50', INDEX, 'NSE', '13', True),
    Instrument('BANKNIFTY', 'Nifty Bank', INDEX, 'NSE', '25', True),
    Instrument('SENSEX', 'Sensex', INDEX, 'BSE', '51', True),
    Instrument('FINNIFTY', 'Finnifty', INDEX, 'NSE', '27', True),
)


def _key(text: str) -> str:
    """Lookup key: upper case, without spaces, hyphens or underscores."""
    return re.sub(r'[\s_-]+', '', text.upper())


def _local_date(http_date: Optional[str]) -> Optional[date]:
    """Date of an HTTP date header in the configured timezone, or None."""
    try:
        return parsedate_to_datetime(http_date).astimezone(ZoneInfo(config.TIMEZONE)).date()
    except (TypeError, ValueError):
        return None


def _lines(response: requests.Response, deadline: float) -> Iterator[str]:
    decoder = codecs.getincrementaldecoder('utf-8')(errors='replace')
    pending = ''
    try:
        for chunk in response.iter_content(chunk_size=65536):
            if time.monotonic() > deadline:
                raise InstrumentError("download took too long")
            *complete, pending = (pending + decoder.decode(chunk)).split('\n')
            yield from complete
        if pending:
            yield pending
    finally:
        response.close()


def download(url: str) -> Tuple[Iterator[str], Optional[date]]:
    """Open the CSV at `url` as a stream.

    Returns:
        (lines, date the file was last modified, from the Last-Modified header, if sent)

    Raises:
        requests.RequestException: on connection errors, timeouts or a non-200 status.
        InstrumentError: while iterating, once the download has taken DOWNLOAD_DEADLINE_SECONDS.
    """
    deadline = time.monotonic() + DOWNLOAD_DEADLINE_SECONDS
    response = requests.get(url, stream=True, timeout=(CONNECT_TIMEOUT, READ_TIMEOUT))
    try:
        response.raise_for_status()
    except requests.RequestException:
        response.close()
        raise
    return _lines(response, deadline), _local_date(response.headers.get('Last-Modified'))


def parse(lines: Iterable[str]) -> List[Instrument]:
    """Reduce Dhan's detailed scrip master to indices and F&O stocks.

    Kept: every INDEX row, and every stock that has OPTSTK rows (NSE listing
    preferred, BSE only when there is no NSE one). An index is marked
    `has_options` when OPTIDX rows on its exchange name it as the underlying.
    Commodity and currency rows are ignored.

    Raises:
        InstrumentError: if the header lacks a required column, or the result is too
            small to be a real list (MIN_INDICES, MIN_STOCKS).
    """
    reader = csv.reader(lines)
    header = next(reader, None) or []
    try:
        exch_i, id_i, instr_i, und_id_i, und_sym_i, name_i = (header.index(c) for c in REQUIRED_COLUMNS)
    except ValueError:
        raise InstrumentError("unexpected CSV header (the detailed scrip master is required)") from None
    width = max(exch_i, id_i, instr_i, und_id_i, und_sym_i, name_i) + 1

    indices = []            # (exchange, symbol, security_id, display name)
    index_options = set()   # (exchange, underlying symbol) seen in OPTIDX rows
    stock_options = {}      # exchange -> {symbol: equity security_id}
    equity_names = {}       # (exchange, security_id) -> display name
    for row in reader:
        if len(row) < width:
            continue
        exchange, kind = row[exch_i], row[instr_i]
        if kind == 'OPTSTK':
            stock_options.setdefault(exchange, {})[row[und_sym_i]] = row[und_id_i]
        elif kind == 'OPTIDX':
            index_options.add((exchange, row[und_sym_i]))
        elif kind == 'EQUITY':
            equity_names[(exchange, row[id_i])] = row[name_i]
        elif kind == 'INDEX':
            indices.append((exchange, row[und_sym_i], row[id_i], row[name_i]))

    if len(indices) < MIN_INDICES:
        raise InstrumentError(f"only {len(indices)} index rows found")

    option_keys = {(exchange, ALIASES.get(_key(symbol), symbol)) for exchange, symbol in index_options}
    result = [Instrument(symbol, name, INDEX, exchange, security_id, (exchange, symbol) in option_keys)
              for exchange, symbol, security_id, name in indices]
    taken = {_key(instrument.symbol) for instrument in result}
    for exchange in ('NSE', 'BSE'):
        for symbol, security_id in stock_options.get(exchange, {}).items():
            # The option rows give the underlying's equity ID; skip any that has no equity row
            if _key(symbol) in taken or (exchange, security_id) not in equity_names:
                continue
            taken.add(_key(symbol))
            result.append(Instrument(symbol, equity_names[(exchange, security_id)], STOCK, exchange,
                                     security_id, True))
    if len(result) - len(indices) < MIN_STOCKS:
        raise InstrumentError("no F&O stocks found")
    return result


class InstrumentMaster:
    """In-memory symbol index, refreshed lazily once per local day.

    The first lookup of a day loads that day's cache file, or downloads the
    list and writes it. Lookups never wait for a refresh once any list is
    loaded: one thread refreshes while the others keep using the previous
    list. If the refresh fails, the previous list stays in use (or the newest
    cache file, or FALLBACK) and the download is retried after RETRY_SECONDS.
    """

    def __init__(self, url: str, cache_dir: Path, refresh: bool = True,
                 fetch: Callable[[str], Tuple[Iterable[str], Optional[date]]] = download,
                 today: Optional[Callable[[], date]] = None):
        self.url = url
        self.cache_dir = Path(cache_dir)
        self.refresh = refresh
        self._fetch = fetch
        self._today = today or (lambda: datetime.now(ZoneInfo(config.TIMEZONE)).date())
        self._lock = threading.Lock()
        self._retry_at = 0.0
        self._checked_on: Optional[date] = None
        self._stale_retry_on: Optional[date] = None
        self.source = 'fallback'
        self.as_of: Optional[str] = None
        self._set(list(FALLBACK))

    def _set(self, instruments: List[Instrument]) -> None:
        by_key = {_key(instrument.symbol): instrument for instrument in instruments}
        for instrument in instruments:
            if instrument.type == INDEX:
                by_key.setdefault(_key(instrument.name), instrument)
        for alias, symbol in ALIASES.items():
            if _key(symbol) in by_key:
                by_key.setdefault(alias, by_key[_key(symbol)])
        self._instruments = sorted(instruments, key=lambda i: (not i.has_options, i.symbol.upper()))
        self._by_key = by_key

    def _cache_path(self, day: date) -> Path:
        return self.cache_dir / f'instruments-{day.isoformat()}.json'

    def _read_cache(self, path: Path) -> Optional[List[Instrument]]:
        try:
            payload = json.loads(path.read_text(encoding='utf-8'))
            if payload['version'] != CACHE_VERSION:
                return None
            return [Instrument(*row) for row in payload['instruments']] or None
        except FileNotFoundError:
            return None
        except (OSError, ValueError, KeyError, TypeError) as e:
            logger.warning(f"Ignoring unreadable instrument cache {path.name} ({type(e).__name__})")
            return None

    def _write_cache(self, day: date, instruments: List[Instrument]) -> None:
        path = self._cache_path(day)
        tmp = path.with_suffix('.tmp')
        rows = [[i.symbol, i.name, i.type, i.exchange, i.security_id, i.has_options] for i in instruments]
        try:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            with tmp.open('w', encoding='utf-8') as f:
                json.dump({'version': CACHE_VERSION, 'instruments': rows}, f)
                f.flush()
                os.fsync(f.fileno())
            tmp.replace(path)
            for old in self.cache_dir.glob('instruments-*.json'):
                if old != path:
                    old.unlink(missing_ok=True)
        except OSError as e:
            logger.warning(f"Could not write the instrument cache ({type(e).__name__}); it stays in memory")
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass

    def _newest_cache(self) -> Tuple[Optional[List[Instrument]], Optional[str]]:
        for path in sorted(self.cache_dir.glob('instruments-*.json'), reverse=True):
            instruments = self._read_cache(path)
            if instruments:
                return instruments, path.stem.removeprefix('instruments-')
        return None, None

    def ensure_current(self) -> None:
        """Load today's instrument list if it is not loaded yet. Never raises.

        With a list already loaded this never waits: if another thread is
        refreshing, the caller keeps the current list. With nothing loaded it
        waits up to COLD_START_WAIT_SECONDS for the loading thread, then
        carries on with the built-in fallback.
        """
        today = self._today()
        if self._checked_on == today:
            return
        loaded = self.source != 'fallback'
        if loaded and time.monotonic() < self._retry_at:
            return
        if not self._lock.acquire(blocking=not loaded, timeout=-1 if loaded else COLD_START_WAIT_SECONDS):
            return
        try:
            if self._checked_on != today:
                self._refresh(today)
        finally:
            self._lock.release()

    def _refresh(self, today: date) -> None:
        cached = self._read_cache(self._cache_path(today))
        if cached:
            self._use(cached, today)
            self._checked_on = today
            return
        if self.source == 'fallback':
            # An older list beats the built-in four, and lets other lookups stop waiting
            instruments, as_of = self._newest_cache()
            if instruments:
                self._use(instruments, date.fromisoformat(as_of))
        if not self.refresh:
            self._checked_on = today
            return
        if time.monotonic() < self._retry_at:
            return
        try:
            started = time.monotonic()
            lines, published = self._fetch(self.url)
            instruments = parse(lines)
            logger.info(f"Instrument list downloaded: {len(instruments)} underlyings "
                        f"in {time.monotonic() - started:.1f}s")
        except Exception as e:
            self._retry_at = time.monotonic() + RETRY_SECONDS
            logger.warning(
                f"Instrument list download failed ({type(e).__name__}); using "
                f"{'the built-in four indices' if self.source == 'fallback' else f'the list of {self.as_of}'}"
                f" and retrying in {RETRY_SECONDS // 60} minutes"
            )
            return
        as_of = min(published or today, today)
        self._write_cache(as_of, instruments)
        self._use(instruments, as_of)
        if as_of < today and self._stale_retry_on != today:
            self._stale_retry_on = today
            self._retry_at = time.monotonic() + STALE_RETRY_SECONDS
            logger.info(f"Instrument list was last published on {as_of}; checking once more later today")
        else:
            self._checked_on = today

    def _use(self, instruments: List[Instrument], as_of: date) -> None:
        self._set(instruments)
        self.source, self.as_of = 'instrument-master', as_of.isoformat()

    def lookup(self, symbol: str) -> Optional[Instrument]:
        """Find an underlying by symbol, index display name or alias (case-insensitive)."""
        self.ensure_current()
        return self._by_key.get(_key(symbol))

    def resolve(self, symbol: str) -> Optional[Tuple[str, str, str]]:
        """(security_id, segment, instrument) for a symbol, or None if unknown."""
        instrument = self.lookup(symbol)
        return (instrument.security_id, instrument.segment, instrument.instrument) if instrument else None

    def suggest(self, symbol: str, limit: int = 5) -> List[str]:
        """Known symbols that look like `symbol`: prefix matches first, then close spellings."""
        self.ensure_current()
        key = _key(symbol)
        keys = {_key(i.symbol): i.symbol for i in self._instruments}
        matches = [s for k, s in keys.items() if key and k.startswith(key)]
        matches += [keys[k] for k in difflib.get_close_matches(key, list(keys), n=limit, cutoff=0.7)]
        return list(dict.fromkeys(matches))[:limit]

    def search(self, prefix: str = '', type: Optional[str] = None, limit: int = 50) -> List[Instrument]:
        """Underlyings whose symbol or name starts with `prefix`; option-able ones first."""
        self.ensure_current()
        key = _key(prefix)
        found = []
        for instrument in self._instruments:
            if type and instrument.type != type:
                continue
            if _key(instrument.symbol).startswith(key) or _key(instrument.name).startswith(key):
                found.append(instrument)
                if len(found) == limit:
                    break
        return found

    def __len__(self) -> int:
        self.ensure_current()
        return len(self._instruments)


def _data_dir() -> Path:
    """Directory of the SQLite database when there is one, else ./data."""
    prefix = 'sqlite:///'
    if config.DATABASE_URL.startswith(prefix) and ':memory:' not in config.DATABASE_URL:
        return Path(config.DATABASE_URL[len(prefix):]).parent
    return Path('data')


instrument_master = InstrumentMaster(config.INSTRUMENTS_URL, _data_dir(), refresh=config.INSTRUMENTS_REFRESH)
