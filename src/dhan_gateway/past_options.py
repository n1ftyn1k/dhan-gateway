"""Past candles of one index option contract.

Dhan's data follows a distance from the market ("two strikes above, nearest week"), so the strike and
the expiry behind it change all the time. This module works out which positions the contract went
through each day, fetches those, keeps the minutes in which the contract traded and lists the rest as gaps.
"""

from collections.abc import Iterable
from datetime import date, datetime, timedelta
from itertools import groupby
from operator import itemgetter
from typing import Any, NamedTuple
from zoneinfo import ZoneInfo

from dhan_gateway.cache_manager import cache_manager
from dhan_gateway.client import PastCandle, PastGap, PastOption
from dhan_gateway.dhanhq_client import dhanhq_client
from dhan_gateway.expiries import CONTRACTS, Label, dhan_label, is_certain, is_trading_day, reach
from dhan_gateway.greeks import black_scholes, implied_volatility
from dhan_gateway.market_calendar import OutsideCalendarError, market_day
from dhan_gateway.past_calendar import SPECIAL, WHOLE_DAY
from dhan_gateway.routes._common import cached_fetch

IST = ZoneInfo('Asia/Kolkata')
YEAR = 365 * 24 * 3600
EXPIRY_TIME = '15:30'

TOO_FAR = 'strike too far from the market'
TOO_EARLY = 'expiry too far away'
UNCLEAR = "cannot tell this expiry from others in Dhan's data"
NO_TRADE = "no trade in Dhan's data"
NO_DATA = 'no data from Dhan'
NO_HOURS = 'trading hours not known'

# After this long, a position without data stays without
SETTLED = timedelta(days=7)
# From here on an expiring contract stops with the index, before the other contracts
EARLY_LAST_CLOSE_FROM = date(2026, 12, 7)

GREEKS = ('delta', 'gamma', 'theta', 'vega')


class Session(NamedTuple):
    """Epoch seconds of a day's trading in the contract, and of the moment the index stops moving."""
    parts: list[tuple[int, int]]
    index_close: int

    @property
    def minutes(self) -> list[int]:
        return [minute for start, end in self.parts for minute in range(start, end, 60)]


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
        if session is None:
            gaps.append(_gap(_epoch(day, '00:00'), _epoch(day + timedelta(days=1), '00:00'), NO_HOURS))
            continue
        label = dhan_label(symbol, expiry, day)
        if label is None or not is_certain(symbol, expiry, day):
            gaps += _gaps(dict.fromkeys(session.minutes, TOO_EARLY if label is None else UNCLEAR))
            continue
        trades, missing, cached = _follow(symbol, label, strike, option_type, day, session)
        all_cached = all_cached and cached
        # A candle with trades is whole although some of its minutes had none
        filled = {_candle_start(minute, session, interval) for minute in trades}
        gaps += _gaps({minute: reason for minute, reason in missing.items()
                       if reason != NO_TRADE or _candle_start(minute, session, interval) not in filled})
        candles += _candles(list(trades.values()), session, interval, strike, option_type, _epoch(expiry, EXPIRY_TIME))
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


def _today() -> date:
    return datetime.now(IST).date()


def _epoch(day: date, clock: str) -> int:
    return int(datetime.fromisoformat(f"{day}T{clock}").replace(tzinfo=IST).timestamp())


def _session(day: date, expiry: date) -> Session | None:
    """Trading hours on a trading day; None where the exchanges have not announced them."""
    if day in SPECIAL:
        parts = SPECIAL[day]
        index_close = parts[-1][1]
    else:
        try:
            hours = market_day(day)
            parts = ((hours['derivatives']['open'], hours['derivatives']['close']),)
            index_close = hours['equity']['close']
        except OutsideCalendarError:
            parts, index_close = WHOLE_DAY, EXPIRY_TIME
        if index_close is None:
            return None
        if day == expiry and day >= EARLY_LAST_CLOSE_FROM:
            parts = ((parts[0][0], min(parts[0][1], EXPIRY_TIME)),)
    return Session([(_epoch(day, start), _epoch(day, end)) for start, end in parts], _epoch(day, index_close))


def _position(symbol: str, label: Label, offset: int, option_type: str, day: date) -> tuple[list[dict[str, Any]], bool]:
    """Dhan's rows for one position on one day, shared by all contracts that went through it.

    Returns:
        (rows, whether they came from the cache)
    """
    key = {'symbol': symbol, 'flag': label.flag, 'code': label.code, 'offset': offset, 'option_type': option_type,
           'day': day}

    def fetch() -> dict[str, Any]:
        rows = dhanhq_client.get_rolling_option(symbol, *label, offset, option_type, day.isoformat())
        # Not cached: data of the last days may still arrive
        return {'rows': rows} if rows or _today() - day > SETTLED else {}

    found, cached = cached_fetch(
        f"past_option:{':'.join(map(str, key.values()))}",
        lambda: cache_manager.get('past_option', **key),
        fetch,
        lambda found: cache_manager.set('past_option', found, **key),
    )
    return found.get('rows', []), cached


def _follow(symbol: str, label: Label, strike: int, option_type: str, day: date,
            session: Session) -> tuple[dict[int, dict[str, Any]], dict[int, str], bool]:
    """One day of the contract.

    Returns:
        (its row by minute, the reason by minute without one, whether all of it came from the cache)
    """
    step, limit, minutes = CONTRACTS[symbol].strike_step, reach(label, day), session.minutes
    positions = range(-limit, limit + 1)
    rows: dict[int, list[dict[str, Any]]] = {}
    at_the_money: dict[int, float] = {}
    all_cached = regular = True

    def load(offsets: Iterable[int]) -> None:
        nonlocal all_cached, regular
        for offset in offsets:
            if offset in rows:
                continue
            rows[offset], cached = _position(symbol, label, offset, option_type, day)
            all_cached = all_cached and cached
            for row in rows[offset]:
                middle = at_the_money.setdefault(row['timestamp'], row['strike'] - offset * step)
                # In earlier years some strikes were further apart, so that n positions are not n steps
                regular = regular and abs(middle - row['spot']) <= step / 2 + 0.01 \
                    and row['strike'] == middle + offset * step

    load([0])
    while regular and (wanted := _offsets(strike, step, limit, session, at_the_money) - rows.keys()):
        load(sorted(wanted))
    # The furthest position proves the distance between strikes, if it has rows
    proven = all(rows.get(offset, True) for offset in (-limit, limit))
    if not (regular and proven and at_the_money.keys() >= set(minutes)):
        load(positions)

    strikes: dict[int, dict[int, float]] = {}
    for offset, found in rows.items():
        for row in found:
            strikes.setdefault(row['timestamp'], {})[offset] = row['strike']

    def reason(minute: int) -> str:
        if minute not in strikes:
            return NO_DATA
        if regular:
            return TOO_FAR if abs(strike - at_the_money[minute]) > limit * step else NO_TRADE
        seen = strikes[minute].values()
        if min(seen) <= strike <= max(seen):
            return NO_TRADE
        furthest = limit if strike > max(seen) else -limit
        return TOO_FAR if furthest in strikes[minute] else NO_DATA

    trades = _trades((row for found in rows.values() for row in found if row['strike'] == strike and row['volume']),
                     session)
    return trades, {minute: reason(minute) for minute in minutes if minute not in trades}, all_cached


def _offsets(strike: int, step: int, limit: int, session: Session, at_the_money: dict[int, float]) -> set[int]:
    """The positions a strike went through, with those it may have had in minutes that show no position.

    Beyond Dhan's reach that is the furthest position on the strike's side.
    """
    wanted: set[int] = set()
    around: list[int] = []
    hole = False
    # Closing trades can have a stamp, and a position, of their own
    closings = [end for _, end in session.parts if end in at_the_money]
    for minute in sorted({*session.minutes, *closings}):
        if minute not in at_the_money:
            hole = True
            continue
        around = [*around[-1:], round((strike - at_the_money[minute]) / step)]
        wanted.add(around[-1])
        if hole:
            wanted.update(range(min(around) - 1, max(around) + 2))
        hole = False
    if hole and around:
        wanted.update(range(around[-1] - 1, around[-1] + 2))
    return {max(-limit, min(limit, offset)) for offset in wanted}


def _trades(rows: Iterable[dict[str, Any]], session: Session) -> dict[int, dict[str, Any]]:
    """The contract's rows by minute, within trading hours."""
    trades: dict[int, dict[str, Any]] = {}
    for row in sorted(rows, key=itemgetter('timestamp')):
        for start, end in session.parts:
            if start <= row['timestamp'] < end:
                trades[row['timestamp']] = row
            elif row['timestamp'] == end:
                # Trades stamped with the closing second belong to the last minute
                last = end - 60
                trades[last] = {**_combine([trades[last], row] if last in trades else [row]), 'timestamp': last}
    return trades


def _gaps(missing: dict[int, str]) -> list[PastGap]:
    """Consecutive minutes with the same reason as one gap."""
    runs: list[list[Any]] = []
    for minute, reason in missing.items():
        if runs and runs[-1][1:] == [minute, reason]:
            runs[-1][1] += 60
        else:
            runs.append([minute, minute + 60, reason])
    return [_gap(*run) for run in runs]


def _gap(start: int, end: int, reason: str) -> PastGap:
    first, last = (datetime.fromtimestamp(moment, IST).strftime('%Y-%m-%dT%H:%M') for moment in (start, end))
    return {'from': first, 'to': last, 'reason': reason}


def _candle_start(minute: int, session: Session, interval: int) -> int:
    """The start of the candle that a minute belongs to; candles are counted from the last opening."""
    opening = max(start for start, _ in session.parts if start <= minute)
    return minute - (minute - opening) % (interval * 60)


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
    candles = []
    for start, group in groupby(minutes, key=lambda row: _candle_start(row['timestamp'], session, interval)):
        rows = list(group)
        candle = _combine(rows)
        closed = rows[-1]['timestamp'] + 60
        candles.append({
            'timestamp': start,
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
