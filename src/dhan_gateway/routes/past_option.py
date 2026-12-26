"""Past candles of one option contract."""

from datetime import date, datetime, timedelta
from threading import BoundedSemaphore

from flask import Blueprint, g, request

from dhan_gateway.dhanhq_client import DhanHQRateLimitError
from dhan_gateway.expiries import CONTRACTS, FIRST_DAY, is_trading_day, nearest_expiries
from dhan_gateway.market_calendar import IST
from dhan_gateway.past_options import PastOption, past_option
from dhan_gateway.routes._common import ApiError, api_endpoint, parse_date, require_symbol

past_option_bp = Blueprint('past_option', __name__, url_prefix='/api/v1')

INTERVALS = ('1', '5', '15', '60')
DEFAULT_INTERVAL = '5'
MAX_DAYS = 14
# Dhan lists index options no further ahead than this
MAX_AHEAD = timedelta(days=366)

# A request can take most of a minute; the gateway's other threads stay free for live data
_running = BoundedSemaphore(2)


def _today() -> date:
    return datetime.now(IST).date()


def _strike(text: str, symbol: str) -> int:
    if not (text.isascii() and text.isdigit() and int(text)):
        raise ApiError("strike must be a whole number")
    strike, step = int(text), CONTRACTS[symbol].strike_step
    if strike % step:
        below = strike - strike % step
        raise ApiError(f"{symbol} strikes are multiples of {step}, such as {below} or {below + step}")
    return strike


def _expiry(text: str, symbol: str) -> date:
    expiry = parse_date(text, 'expiry')
    if expiry < FIRST_DAY:
        raise ApiError(f"Past option candles start on {FIRST_DAY}")
    if expiry - _today() > MAX_AHEAD:
        raise ApiError(f"The expiry {expiry} is too far ahead")
    nearest = nearest_expiries(symbol, expiry)
    if expiry not in nearest:
        raise ApiError(f"{symbol} has no expiry on {expiry}. The nearest: {', '.join(map(str, nearest))}")
    return expiry


def _days(expiry: date) -> tuple[date, date]:
    """The requested range; by default the contract's last finished trading day."""
    yesterday = _today() - timedelta(days=1)
    if text := request.args.get('to_date'):
        last = parse_date(text, 'to_date')
        if last > expiry:
            raise ApiError(f"to_date is after the contract expired on {expiry}")
        if last > yesterday:
            raise ApiError(f"Only finished days are available, up to {yesterday}")
    else:
        last = min(expiry, yesterday)
        while not is_trading_day(last):
            last -= timedelta(days=1)

    text = request.args.get('from_date')
    first = parse_date(text, 'from_date') if text else last
    if first > last:
        raise ApiError(f"from_date must not be after to_date ({last})")
    if first < FIRST_DAY:
        raise ApiError(f"Past option candles start on {FIRST_DAY}")
    if (last - first).days >= MAX_DAYS:
        raise ApiError(f"The range is limited to {MAX_DAYS} days per request")
    return first, last


@past_option_bp.route('/past-option/<symbol>/<expiry>/<strike>/<option_type>', methods=['GET'])
@api_endpoint
def get_past_option(symbol: str, expiry: str, strike: str, option_type: str) -> PastOption:
    """
    Get past candles with Greeks for one index option contract.

    Query Parameters:
        from_date: Start date, YYYY-MM-DD (optional, defaults to to_date)
        to_date: End date, YYYY-MM-DD, inclusive (optional, defaults to the last finished trading day)
        interval: Candle size in minutes (1, 5, 15, 60; default 5)

    At most 14 days per request.
    """
    symbol = require_symbol(symbol)
    if symbol not in CONTRACTS:
        raise ApiError(f"Past option candles are available for {', '.join(CONTRACTS)}")
    option_type = option_type.upper()
    if option_type not in ('CE', 'PE'):
        raise ApiError("option_type must be CE or PE")
    interval = request.args.get('interval', DEFAULT_INTERVAL)
    if interval not in INTERVALS:
        raise ApiError(f"interval must be one of: {', '.join(INTERVALS)} (minutes)")
    contract_expiry, contract_strike = _expiry(expiry, symbol), _strike(strike, symbol)
    first, last = _days(contract_expiry)
    if not _running.acquire(blocking=False):
        raise DhanHQRateLimitError("Two past option requests are already running. Try again in a few seconds.", 5)
    try:
        data, g.cache_hit = past_option(symbol, contract_expiry, contract_strike, option_type, first, last,
                                        int(interval))
    finally:
        _running.release()
    return data
