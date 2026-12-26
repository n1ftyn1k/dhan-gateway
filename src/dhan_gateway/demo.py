"""Made-up market data for `dhan-gateway --demo`, in the response format of Dhan's API.

`respond` takes the place of the HTTP call to Dhan, so everything above it (field mapping, cache,
rate limiter, metrics) runs as in production.

A price is a function of the index and the minute only: a sum of slow and fast waves around a round
base that is nowhere near the real index. The same minute gives the same price on every machine, and
chains, intraday candles and daily candles all read the same path. Nothing is stored.
"""

import json
import math
import time
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from functools import lru_cache
from itertools import islice
from typing import Any, NamedTuple
from zoneinfo import ZoneInfo

from flask import Response, current_app, jsonify, request

from dhan_gateway.expiries import CONTRACTS, Label, expiries_from, is_trading_day, reach
from dhan_gateway.greeks import Option, black_scholes
from dhan_gateway.market_calendar import OutsideCalendarError, market_day

IST = ZoneInfo('Asia/Kolkata')
IST_OFFSET_MINUTES = 330
MINUTES_PER_DAY = 1440
MINUTES_PER_YEAR = 365 * MINUTES_PER_DAY

HISTORY = timedelta(days=5 * 365)
# The gateway caches expiry lists for an hour, so it can ask for a chain that has left the list
EXPIRED_CHAINS_KEPT = timedelta(days=7)
STRIKES_EACH_SIDE = 40
TICK = 0.05
LOT = 50

# (period in minutes, amplitude as a fraction of the base); the amplitudes add up to less than 5%
WAVES = ((139_680, 0.020), (33_120, 0.012), (7_630, 0.007), (1_580, 0.004), (97, 0.0015), (23, 0.0006), (7, 0.0003))
NOISE = 0.0002


@dataclass(frozen=True)
class Index:
    security_id: int
    symbol: str
    base: float
    volatility: float

    @property
    def step(self) -> int:
        return CONTRACTS[self.symbol].strike_step


INDICES = {index.security_id: index for index in (
    Index(13, 'NIFTY', 10_000, 0.12),
    Index(25, 'BANKNIFTY', 20_000, 0.14),
    Index(27, 'FINNIFTY', 10_000, 0.13),
    Index(51, 'SENSEX', 30_000, 0.125),
)}


class DemoResponse:
    """The parts of `requests.Response` the Dhan client reads."""

    def __init__(self, body: dict[str, Any], status_code: int = 200):
        self.status_code = status_code
        self._body = body

    def json(self) -> dict[str, Any]:
        return self._body

    @property
    def text(self) -> str:
        return json.dumps(self._body)


def respond(endpoint: str, data: dict[str, Any] | None) -> DemoResponse:
    """Answer a Dhan API request with made-up data."""
    data = data or {}
    index = INDICES.get(int(data.get('UnderlyingScrip') or data.get('securityId') or 0))
    if index:
        if endpoint == '/optionchain/expirylist':
            return DemoResponse({'data': [day.isoformat() for day in _expiries(index, _now().date())],
                                 'status': 'success'})
        if endpoint == '/optionchain':
            return DemoResponse({'data': _chain(index, date.fromisoformat(data['Expiry'])), 'status': 'success'})
        if endpoint == '/charts/historical':
            return DemoResponse(_daily(index, date.fromisoformat(data['fromDate']), date.fromisoformat(data['toDate'])))
        if endpoint == '/charts/intraday':
            return DemoResponse(_intraday(index, datetime.fromisoformat(data['fromDate']),
                                          datetime.fromisoformat(data['toDate']), int(data['interval'])))
        if endpoint == '/charts/rollingoption':
            side = 'ce' if data['drvOptionType'] == 'CALL' else 'pe'
            return DemoResponse({'data': {side: _rolling(index, side, date.fromisoformat(data['fromDate']),
                                                         data['expiryFlag'], int(data['expiryCode']),
                                                         int(data['strike'].removeprefix('ATM') or 0))}})
    return DemoResponse({'errorMessage': 'Not part of the demo'}, 404)


# Flask hooks, registered in demo mode only

def is_marked(endpoint: str) -> bool:
    """Whether responses of a Flask endpoint carry `"demo": true`; calendar and symbols are real data."""
    return (endpoint.partition('.')[0] in ('option_chain', 'ohlc', 'past_option')
            or endpoint in ('auth.get_token_status', 'health.health_check', 'root'))


def mark_response(response: Response) -> Response:
    """after_request hook: say in the JSON body that the data is made up."""
    if request.endpoint and is_marked(request.endpoint) and response.is_json:
        response.set_data(current_app.json.dumps({**response.get_json(), 'demo': True}))
    return response


def block_token_actions() -> tuple[Response, int] | None:
    """before_request hook: refuse everything that would obtain, store or renew a token."""
    action = (request.blueprint == 'auth' and request.method == 'POST'
              or request.blueprint == 'manual_auth' and request.endpoint not in ('manual_auth.login',
                                                                                 'manual_auth.logout'))
    if not action:
        return None
    return jsonify({
        'success': False,
        'error': 'Not available in demo mode',
        'message': 'There is no Dhan account behind this gateway',
        'timestamp': time.time(),
    }), 403


# Time. Minutes are counted from the Unix epoch.

def _now() -> datetime:
    return datetime.now(IST)


def _minute(day: date, hour: int = 0, minute: int = 0) -> int:
    """Epoch minute of a time of day in IST."""
    return (day.toordinal() - date(1970, 1, 1).toordinal()) * MINUTES_PER_DAY - IST_OFFSET_MINUTES + hour * 60 + minute


@lru_cache(maxsize=4096)
def _trades(day: date, segment: str = 'equity') -> tuple[bool, range]:
    """Whether a day is a trading day, and the minutes of its session (none while its hours are not announced)."""
    try:
        info = market_day(day)
    except OutsideCalendarError:
        trading, hours = is_trading_day(day), ('09:15', '15:30')
    else:
        trading, hours = info['is_trading_day'], (info[segment]['open'], info[segment]['close'])
    if not trading or None in hours:
        return trading, range(0)
    start, end = (_minute(day, *map(int, clock.split(':'))) for clock in hours)
    return trading, range(start, end)


def _last_minute(before: int, day: date) -> int:
    """The latest traded minute up to and including `before`, a minute of `day`."""
    while True:
        session = _trades(day)[1]
        if session and session.start <= before:
            return min(before, session[-1])
        day -= timedelta(days=1)


# Prices

def _hash(*parts: int) -> float:
    """A repeatable number in [0, 1)."""
    value = 0x9E3779B9
    for part in parts:
        value = ((value ^ part) * 0x5BD1E995) & 0xFFFFFFFFFFFF
        value ^= value >> 23
    return (value & 0xFFFFFF) / 0x1000000


def _price(index: Index, minute: int) -> float:
    """The index at the end of a minute."""
    move = NOISE * (2 * _hash(index.security_id, minute) - 1)
    for number, (period, amplitude) in enumerate(WAVES, start=1):
        move += amplitude * math.sin(math.tau * minute / period + index.security_id * number)
    return round(index.base * (1 + move), 2)


class Candle(NamedTuple):
    minute: int
    open: float
    high: float
    low: float
    close: float


def _candles(index: Index, session: range, size: int) -> Iterator[Candle]:
    """Candles of `size` minutes over the traded minutes of one session."""
    wick = index.base * NOISE
    for start in range(session.start, session.stop, size):
        close = opened = _price(index, start - 1)
        high, low = 0.0, math.inf
        for minute in range(start, min(start + size, session.stop)):
            previous, close = close, _price(index, minute)
            high = max(high, max(previous, close) + wick * _hash(index.security_id, minute, 1))
            low = min(low, min(previous, close) - wick * _hash(index.security_id, minute, 2))
        yield Candle(start, opened, round(high, 2), round(low, 2), close)


def _sessions(first: date, last: date) -> Iterator[tuple[date, range]]:
    """The traded minutes of each day from `first` to `last`, up to now."""
    now = _now()
    current = _minute(now.date(), now.hour, now.minute)
    day = max(first, now.date() - HISTORY)
    while day <= min(last, now.date()):
        session = _trades(day)[1]
        if session:
            yield day, range(session.start, min(session.stop, current + 1))
        day += timedelta(days=1)


def _daily(index: Index, first: date, end: date) -> dict[str, list]:
    """Daily candles; like Dhan's, without the end date."""
    return _arrays(candle._replace(minute=_minute(day))
                   for day, session in _sessions(first, end - timedelta(days=1))
                   for candle in _candles(index, session, MINUTES_PER_DAY))


def _intraday(index: Index, start: datetime, end: datetime, size: int) -> dict[str, list]:
    first, last = (_minute(moment.date(), moment.hour, moment.minute) for moment in (start, end))
    return _arrays(candle for _, session in _sessions(start.date(), end.date())
                   for candle in _candles(index, session, size) if first <= candle.minute < last)


def _arrays(candles: Iterator[Candle]) -> dict[str, list]:
    """Dhan sends candles as one array per field."""
    rows = list(candles)
    return {
        **{name: [getattr(row, name) for row in rows] for name in ('open', 'high', 'low', 'close')},
        'volume': [0] * len(rows),  # an index is not traded itself
        'timestamp': [row.minute * 60 for row in rows],
    }


# Options

def _expiries(index: Index, today: date) -> list[date]:
    """The next four weekly expiries (if the index has them) and the next three month-ends."""
    nearest = 4 if CONTRACTS[index.symbol].weekly else 0
    weeklies = (expiry.day for expiry in islice(expiries_from(index.symbol, today), nearest))
    month_ends = (expiry.day for expiry in expiries_from(index.symbol, today) if expiry.monthly)
    return sorted({*weeklies, *islice(month_ends, 3)})


def _volatility(index: Index, spot: float, strike: float, years: float) -> float:
    """Higher for near expiries (term structure) and for far strikes, a little more so for low ones (skew)."""
    distance = math.log(strike / spot)
    return index.volatility * (1 + 0.2 * math.exp(-years * 12)) - 0.08 * distance + 1.2 * distance ** 2


def _chain(index: Index, expiry: date) -> dict[str, Any]:
    """The option chain for an expiry; without strikes if there is no such expiry."""
    now = _now()
    minute = _last_minute(_minute(now.date(), now.hour, now.minute), now.date())
    listed = expiry in _expiries(index, now.date())
    expired = now.date() - EXPIRED_CHAINS_KEPT <= expiry < now.date() and expiry in _expiries(index, expiry)
    if not listed and not expired:
        return {'last_price': _price(index, minute), 'oc': {}}

    # A chain stops moving when its contracts expire
    expires = _minute(expiry, 15, 30)
    minute = min(minute, _last_minute(expires - 1, expiry))
    day = datetime.fromtimestamp(minute * 60, IST).date()
    session = _trades(day)[1]
    yesterday = _last_minute(session.start - 1, day - timedelta(days=1))
    day_before = datetime.fromtimestamp(yesterday * 60, IST).date()
    elapsed = (minute - session.start + 1) / len(session)

    spot = _price(index, minute)
    centre, centre_before = round(spot / index.step), round(_price(index, yesterday) / index.step)
    chain = {}
    for number in range(centre - STRIKES_EACH_SIDE, centre + STRIKES_EACH_SIDE + 1):
        strike = number * index.step
        today, before = (_options(index, strike, expires, at, _price(index, at)) for at in (minute, yesterday))
        volatility = _volatility(index, spot, strike, _years(expires, minute))
        chain[f'{strike:.6f}'] = {
            side: _leg(today[i], _tick(before[i].price), volatility, elapsed,
                       Contract(index.security_id, expiry.toordinal(), number, i),
                       (day.toordinal(), abs(number - centre)), (day_before.toordinal(), abs(number - centre_before)))
            for i, side in enumerate(('ce', 'pe'))
        }
    return {'last_price': spot, 'oc': chain}


def _years(expires: int, minute: int) -> float:
    return max(expires - minute, 1) / MINUTES_PER_YEAR


def _options(index: Index, strike: float, expires: int, minute: int, spot: float) -> tuple[Option, Option]:
    """(call, put) at the end of a minute."""
    years = _years(expires, minute)
    return black_scholes(spot, strike, years, _volatility(index, spot, strike, years))


def _tick(price: float) -> float:
    """Nearest valid price; nothing trades below one tick."""
    return round(max(round(price / TICK), 1) * TICK, 2)


class Contract(NamedTuple):
    security_id: int
    expiry: int
    number: int  # of the strike
    side: int  # 0 call, 1 put


def _leg(option: Option, previous_close: float, volatility: float, elapsed: float, contract: Contract,
         today: tuple[int, int], before: tuple[int, int]) -> dict[str, Any]:
    """One side of a strike as Dhan sends it.

    Args:
        elapsed: the part of the session that is over, 0 to 1.
        today: (day number, distance from the money in strikes).
        before: the same for the previous trading day.
    """
    price = _tick(option.price)
    half_spread = _tick(price * 0.002 + TICK * today[1] / 10)
    bid = max(round(price - half_spread, 2), 0)

    def lots(most: float, when: tuple[int, int], salt: int) -> int:
        day, strikes_away = when
        return LOT * round(most * math.exp(-(strikes_away / 9) ** 2) * (0.7 + 0.6 * _hash(*contract, day, salt)))

    def quantity(salt: int) -> int:
        return LOT * (1 + int(40 * _hash(*contract, today[0], salt)))

    return {
        'average_price': _tick((price + previous_close) / 2),
        'greeks': {
            'delta': round(option.delta, 5),
            'theta': round(option.theta, 5),
            'gamma': round(option.gamma, 5),
            'vega': round(option.vega, 5),
        },
        'implied_volatility': volatility * 100,
        'last_price': price,
        'oi': lots(60_000, today, 1),
        'previous_close_price': previous_close,
        'previous_oi': lots(60_000, before, 1),
        'previous_volume': lots(900_000, before, 2),
        # Unique within an index, and the same for a contract from day to day
        'security_id': (contract.security_id * 1_000_000 + contract.expiry % 1000 * 200 + contract.number % 100 * 2
                        + contract.side),
        'top_ask_price': round(price + half_spread, 2),
        'top_ask_quantity': quantity(3),
        'top_bid_price': bid,
        'top_bid_quantity': quantity(4) if bid else 0,
        'volume': lots(900_000 * elapsed, today, 2),
    }


# The columns of /charts/rollingoption
ROLLING = ('timestamp', 'open', 'high', 'low', 'close', 'volume', 'oi', 'strike', 'spot')


def _rolling(index: Index, side: str, day: date, flag: str, code: int, offset: int) -> dict[str, list]:
    """One day of the option at a distance from the money, minute by minute; empty where Dhan has no data."""
    now = _now()
    if not now.date() - HISTORY <= day <= now.date() or abs(offset) > reach(Label(flag, code), day):
        return {name: [] for name in ROLLING}
    expiries = (expiry.day for expiry in expiries_from(index.symbol, day) if flag == 'WEEK' or expiry.monthly)
    expires = _minute(next(islice(expiries, code - 1, None)), 15, 30)
    first_strike = round(_price(index, _minute(day, 9, 15)) / index.step)
    # Options trade on after the index has stopped
    index_session = _trades(day)[1]

    rows = []
    for minute in _trades(day, 'derivatives')[1]:
        if minute > _minute(now.date(), now.hour, now.minute):
            break
        spot, before = (_price(index, min(at, index_session[-1])) for at in (minute, minute - 1))
        number = round(spot / index.step) + offset
        strike = number * index.step
        opened, close = (_tick(_options(index, strike, expires, at, price)[side == 'pe'].price)
                         for at, price in ((minute - 1, before), (minute, spot)))
        chance = [_hash(index.security_id, expires, number, side == 'pe', minute, salt) for salt in range(3)]
        traded = math.exp(-(offset / 9) ** 2)
        rows.append({
            'timestamp': minute * 60,
            'open': opened,
            'high': _tick(max(opened, close) * (1 + chance[0] / 100)),
            'low': _tick(min(opened, close) * (1 - chance[1] / 100)),
            'close': close,
            'volume': LOT * round(4_000 * traded * chance[2]),
            'oi': LOT * round(60_000 * math.exp(-((number - first_strike) / 9) ** 2)),
            'strike': float(strike),
            'spot': spot,
        })
    return {name: [row[name] for row in rows] for name in ROLLING}
