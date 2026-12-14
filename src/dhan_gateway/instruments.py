"""
Instrument master for dhan-gateway.

Resolves an underlying symbol (index or F&O stock) to the security ID, exchange
segment and instrument type that Dhan's option-chain and charts APIs expect.
The data comes from Dhan's public detailed scrip master CSV, downloaded at most
once per local day, reduced to a few hundred rows and cached as a small JSON
file in the data directory. With no download and no cache the four indices the
gateway has always supported keep working.
"""

import csv
import difflib
import json
import logging
import re
import threading
import time
from dataclasses import dataclass
from datetime import date, datetime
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
DOWNLOAD_DEADLINE_SECONDS = 180
# After a failed download, wait this long before trying again
RETRY_SECONDS = 900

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


def download(url: str) -> Iterator[str]:
    """Stream the CSV at `url` line by line.

    Raises:
        requests.RequestException: on connection errors, timeouts or a non-200 status.
        InstrumentError: if the whole download takes longer than DOWNLOAD_DEADLINE_SECONDS.
    """
    deadline = time.monotonic() + DOWNLOAD_DEADLINE_SECONDS
    with requests.get(url, stream=True, timeout=(CONNECT_TIMEOUT, READ_TIMEOUT)) as response:
        response.raise_for_status()
        response.encoding = 'utf-8'
        for line in response.iter_lines(decode_unicode=True):
            if time.monotonic() > deadline:
                raise InstrumentError("download took too long")
            yield line


def parse(lines: Iterable[str]) -> List[Instrument]:
    """Reduce Dhan's detailed scrip master to indices and F&O stocks.

    Kept: every INDEX row, and every stock that has OPTSTK rows (NSE listing
    preferred, BSE only when there is no NSE one). An index is marked
    `has_options` when OPTIDX rows on its exchange name it as the underlying.
    Commodity and currency rows are ignored.

    Raises:
        InstrumentError: if the header lacks a required column or no index row is found.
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

    if not indices:
        raise InstrumentError("no index rows found")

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
    return result


class InstrumentMaster:
    """In-memory symbol index, refreshed lazily once per local day.

    The first lookup of a day loads that day's cache file, or downloads the
    list and writes it. If that fails, the previous index stays in use (or the
    newest older cache file, or FALLBACK) and the download is retried after
    RETRY_SECONDS.
    """

    def __init__(self, url: str, cache_dir: Path, refresh: bool = True,
                 fetch: Callable[[str], Iterable[str]] = download,
                 today: Optional[Callable[[], date]] = None):
        self.url = url
        self.cache_dir = Path(cache_dir)
        self.refresh = refresh
        self._fetch = fetch
        self._today = today or (lambda: datetime.now(ZoneInfo(config.TIMEZONE)).date())
        self._lock = threading.Lock()
        self._retry_at = 0.0
        self._checked_on: Optional[date] = None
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
        rows = [[i.symbol, i.name, i.type, i.exchange, i.security_id, i.has_options] for i in instruments]
        try:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix('.tmp')
            tmp.write_text(json.dumps({'version': CACHE_VERSION, 'instruments': rows}), encoding='utf-8')
            tmp.replace(path)
            for old in self.cache_dir.glob('instruments-*.json'):
                if old != path:
                    old.unlink(missing_ok=True)
        except OSError as e:
            logger.warning(f"Could not write the instrument cache ({type(e).__name__}); it stays in memory")

    def _newest_cache(self) -> Tuple[Optional[List[Instrument]], Optional[str]]:
        for path in sorted(self.cache_dir.glob('instruments-*.json'), reverse=True):
            instruments = self._read_cache(path)
            if instruments:
                return instruments, path.stem.removeprefix('instruments-')
        return None, None

    def ensure_current(self) -> None:
        """Load today's instrument list if it is not loaded yet. Never raises."""
        today = self._today()
        if self._checked_on == today:
            return
        with self._lock:
            if self._checked_on == today:
                return
            cached = self._read_cache(self._cache_path(today))
            if cached:
                self._use(cached, today.isoformat(), today)
                return
            if not self.refresh:
                self._use_newest_cache()
                self._checked_on = today
                return
            if time.monotonic() < self._retry_at:
                return
            try:
                started = time.monotonic()
                instruments = parse(self._fetch(self.url))
                logger.info(f"Instrument list downloaded: {len(instruments)} underlyings "
                            f"in {time.monotonic() - started:.1f}s")
            except Exception as e:
                self._retry_at = time.monotonic() + RETRY_SECONDS
                self._use_newest_cache()
                logger.warning(
                    f"Instrument list download failed ({type(e).__name__}); using "
                    f"{'the built-in four indices' if self.source == 'fallback' else f'the list of {self.as_of}'}"
                    f" and retrying in {RETRY_SECONDS // 60} minutes"
                )
                return
            self._write_cache(today, instruments)
            self._use(instruments, today.isoformat(), today)

    def _use(self, instruments: List[Instrument], as_of: str, checked_on: date) -> None:
        self._set(instruments)
        self.source, self.as_of, self._checked_on = 'instrument-master', as_of, checked_on

    def _use_newest_cache(self) -> None:
        """Without today's list, an older cached one beats the built-in fallback."""
        if self.source == 'fallback':
            instruments, as_of = self._newest_cache()
            if instruments:
                self._set(instruments)
                self.source, self.as_of = 'instrument-master', as_of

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
