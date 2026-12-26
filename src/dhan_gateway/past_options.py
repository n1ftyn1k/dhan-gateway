"""Past candles of one index option contract.

Dhan's data follows a distance from the market ("two strikes above, nearest week"), so the strike and
the expiry behind it change all the time. This module works out which positions the contract went
through each day, fetches those, keeps the minutes that show the contract and lists the rest as gaps.
"""

from datetime import date, datetime, timedelta
from itertools import groupby
from typing import Any, NamedTuple
from zoneinfo import ZoneInfo

from dhan_gateway.cache_manager import cache_manager
from dhan_gateway.client import PastCandle, PastGap, PastOption
from dhan_gateway.dhanhq_client import dhanhq_client
from dhan_gateway.expiries import CONTRACTS, dhan_label, is_trading_day
from dhan_gateway.greeks import black_scholes, implied_volatility
from dhan_gateway.market_calendar import OutsideCalendarError, market_day
from dhan_gateway.past_calendar import SPECIAL
from dhan_gateway.routes._common import cached_fetch

IST = ZoneInfo('Asia/Kolkata')
YEAR = 365 * 24 * 3600
EXPIRY_TIME = '15:30'

TOO_FAR = 'strike too far from the market'
TOO_EARLY = 'expiry too far away'
NO_DATA = 'no data from Dhan'

GREEKS = ('delta', 'gamma', 'theta', 'vega')


class Session(NamedTuple):
    """Epoch seconds of a day's trading in the contract, and of the moment the index stops moving."""
    start: int
    end: int
    index_close: int


def past_option(symbol: str, expiry: date, strike: int, option_type: str, first: date, last: date,
                interval: int) -> tuple[PastOption, bool]:
    """Candles with Greeks for one contract, both days included.

    Args:
        symbol: one of `CONTRACTS`; the expiry and the strike must exist for it.
        option_type: 'CE' or 'PE'.
        interval: candle size in minutes.

    Returns:
        (the answer, whether all of it came from the cache)

    Raises:
        DhanHQError: Dhan refused or failed a request. There are no partial answers.
    """
    candles: list[PastCandle] = []
    gaps: list[PastGap] = []
    all_cached = True
    for day in (first + timedelta(days=n) for n in range((last - first).days + 1)):
        if not is_trading_day(day):
            continue
        session = _session(day, expiry)
        if dhan_label(symbol, expiry, day) is None:
            gaps.append(_whole_day(day, session, TOO_EARLY))
            continue
        found, cached = _cached_day(symbol, expiry, strike, option_type, day, session)
        all_cached = all_cached and cached
        if found is None:
            gaps.append(_whole_day(day, session, NO_DATA))
            continue
        gaps += found['gaps']
        candles += _candles(found['minutes'], Session(*found['session']), interval, strike, option_type,
                            _epoch(expiry, EXPIRY_TIME))
    return {
        'symbol': symbol,
        'expiry': expiry.isoformat(),
        'strike': strike,
        'option_type': option_type,
        'interval': f"{interval} minutes",
        'from_date': first.isoformat(),
        'to_date': last.isoformat(),
        'count': len(candles),
        'data': candles,
        'gaps': gaps,
    }, all_cached


def _epoch(day: date, clock: str) -> int:
    return int(datetime.fromisoformat(f"{day}T{clock}").replace(tzinfo=IST).timestamp())


def _session(day: date, expiry: date) -> Session | None:
    """Trading hours on a trading day; None where they are not known."""
    if day in SPECIAL:
        return None
    try:
        hours = market_day(day)
        start, end, index_close = hours['derivatives']['open'], hours['derivatives']['close'], hours['equity']['close']
    except OutsideCalendarError:
        start, end, index_close = '09:15', '15:30', '15:30'
    if start is None or end is None or index_close is None:
        return None
    if day == expiry:
        end = min(end, EXPIRY_TIME)
    return Session(_epoch(day, start), _epoch(day, end), _epoch(day, index_close))


def _cached_day(symbol: str, expiry: date, strike: int, option_type: str, day: date,
                session: Session | None) -> tuple[dict[str, Any] | None, bool]:
    key = {'symbol': symbol, 'expiry': expiry, 'strike': strike, 'option_type': option_type, 'day': day}
    return cached_fetch(
        f"past_option:{':'.join(map(str, key.values()))}",
        lambda: cache_manager.get('past_option', **key),
        lambda: _fetch_day(symbol, expiry, strike, option_type, day, session),
        lambda found: cache_manager.set('past_option', found, **key),
    )


def _fetch_day(symbol: str, expiry: date, strike: int, option_type: str, day: date,
               session: Session | None) -> dict[str, Any] | None:
    """The contract's minutes and gaps on one day; None if Dhan has nothing for the day."""
    label = dhan_label(symbol, expiry, day)

    def fetch(offset: int) -> list[dict[str, Any]]:
        return dhanhq_client.get_rolling_option(symbol, *label, offset, option_type, day.isoformat())

    at_the_money = fetch(0)
    if not at_the_money:
        return None
    step = CONTRACTS[symbol].strike_step
    offsets = {row['timestamp']: round((strike - row['strike']) / step) for row in at_the_money}
    rows = list(at_the_money)
    for offset in sorted({offset for offset in offsets.values() if offset and abs(offset) <= label.reach}):
        rows += fetch(offset)
    if session is None:
        times = [row['timestamp'] for row in rows]
        session = Session(min(times), max(times) + 60, max(times) + 60)

    minutes: dict[int, dict[str, Any]] = {}
    for row in sorted((row for row in rows if row['strike'] == strike), key=lambda row: row['timestamp']):
        if session.start <= row['timestamp'] < session.end:
            minutes[row['timestamp']] = row
        elif row['timestamp'] == session.end and row['volume']:
            # Trades stamped with the closing second belong to the last minute
            last = session.end - 60
            minutes[last] = {**_combine([minutes[last], row] if last in minutes else [row]), 'timestamp': last}

    def reason(minute: int) -> str | None:
        if minute in minutes:
            return None
        return TOO_FAR if abs(offsets.get(minute, 0)) > label.reach else NO_DATA

    gaps = []
    for why, missing in groupby(range(session.start, session.end, 60), key=reason):
        if why:
            times = list(missing)
            gaps.append(_gap(times[0], times[-1] + 60, why))
    return {'minutes': list(minutes.values()), 'gaps': gaps, 'session': session}


def _gap(start: int, end: int, reason: str) -> PastGap:
    first, last = (datetime.fromtimestamp(moment, IST).strftime('%Y-%m-%dT%H:%M') for moment in (start, end))
    return {'from': first, 'to': last, 'reason': reason}


def _whole_day(day: date, session: Session | None, reason: str) -> PastGap:
    if session is None:
        return _gap(_epoch(day, '00:00'), _epoch(day + timedelta(days=1), '00:00'), reason)
    return _gap(session.start, session.end, reason)


def _combine(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """One candle out of consecutive ones."""
    return {
        'timestamp': rows[0]['timestamp'],
        'open': rows[0]['open'],
        'high': max(row['high'] for row in rows),
        'low': min(row['low'] for row in rows),
        'close': rows[-1]['close'],
        'volume': sum(row['volume'] for row in rows),
        'oi': rows[-1]['oi'],
        'spot': rows[-1]['spot'],
    }


def _candles(minutes: list[dict[str, Any]], session: Session, interval: int, strike: int, option_type: str,
             expires: int) -> list[PastCandle]:
    size = interval * 60
    candles = []
    for number, group in groupby(minutes, key=lambda row: (row['timestamp'] - session.start) // size):
        rows = list(group)
        candle = _combine(rows)
        closed = rows[-1]['timestamp'] + 60
        candles.append({
            'timestamp': session.start + number * size,
            **{name: candle[name] for name in ('open', 'high', 'low', 'close', 'volume')},
            'open_interest': candle['oi'],
            'spot': candle['spot'],
            # Once the index has stopped, its value no longer fits the option's price
            **_greeks(candle, strike, option_type, (expires - closed) / YEAR if closed <= session.index_close else 0),
        })
    return candles


def _greeks(candle: dict[str, Any], strike: int, option_type: str, years: float) -> dict[str, float | None]:
    """Volatility in percent and the Greeks at the close, in the units of the live chain."""
    volatility = implied_volatility(candle['close'], candle['spot'], strike, years, option_type)
    if volatility is None:
        return dict.fromkeys(('implied_volatility', *GREEKS))
    option = getattr(black_scholes(candle['spot'], strike, years, volatility), option_type)
    return {'implied_volatility': round(volatility * 100, 4),
            **{name: round(getattr(option, name), 5) for name in GREEKS}}
