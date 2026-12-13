"""
OHLC Data API routes for dhan-gateway.

Daily and intraday candles. Date ranges are inclusive on both ends.
"""

import logging
from datetime import date, datetime, timedelta
from typing import Any, Dict
from zoneinfo import ZoneInfo

from flask import Blueprint, g, request

from dhan_gateway.cache_manager import cache_ohlc_data, get_cached_ohlc_data
from dhan_gateway.config import get_config
from dhan_gateway.dhanhq_client import dhanhq_client
from dhan_gateway.routes._common import ApiError, api_endpoint, require_symbol

# Setup logging
logger = logging.getLogger(__name__)

config = get_config()

# Create blueprint
ohlc_bp = Blueprint('ohlc', __name__, url_prefix='/api/v1')

DAILY = 'daily'
INTRADAY_INTERVALS = ('1', '5', '15', '25', '60')
# Dhan serves at most 90 days of intraday candles per request
MAX_INTRADAY_DAYS = 90


def _today() -> date:
    """Today in the configured market timezone (the container clock is usually UTC)."""
    return datetime.now(ZoneInfo(config.TIMEZONE)).date()


def _parse_date(value: str, name: str) -> date:
    try:
        return datetime.strptime(value, '%Y-%m-%d').date()
    except ValueError:
        raise ApiError(f"{name} must be in YYYY-MM-DD format") from None


def _ohlc(symbol: str, interval: str, from_date: str, to_date: str) -> Dict[str, Any]:
    """Validate, read through the cache and build the response for all OHLC routes.

    Args:
        interval: 'daily' or an intraday interval in minutes ('1', '5', '15', '25', '60')
    """
    symbol = require_symbol(symbol)
    if interval != DAILY and interval not in INTRADAY_INTERVALS:
        raise ApiError("interval must be one of: 1, 5, 15, 25, 60 (minutes)")

    start, end = _parse_date(from_date, 'from_date'), _parse_date(to_date, 'to_date')
    if start > end:
        raise ApiError("from_date must not be after to_date")
    if interval != DAILY and (end - start).days > MAX_INTRADAY_DAYS:
        raise ApiError(f"Intraday range is limited to {MAX_INTRADAY_DAYS} days per request")
    from_date, to_date = start.isoformat(), end.isoformat()

    cache_interval = DAILY if interval == DAILY else f"{interval}min"
    ohlc_data = get_cached_ohlc_data(symbol, cache_interval, from_date, to_date)
    if ohlc_data:
        g.cache_hit = True
    else:
        ohlc_data = dhanhq_client.get_historical_data(
            symbol, from_date, to_date, interval=None if interval == DAILY else interval
        )
        if ohlc_data:
            # A range that includes today still has candles forming: cache it only briefly
            ttl = config.CACHE_OPTION_CHAIN_TTL if end >= _today() else None
            cache_ohlc_data(symbol, cache_interval, from_date, to_date, ohlc_data, ttl_seconds=ttl)

    return {
        'symbol': symbol,
        'interval': DAILY if interval == DAILY else f"{interval} minutes",
        'from_date': from_date,
        'to_date': to_date,
        'count': len(ohlc_data),
        'data': ohlc_data
    }


@ohlc_bp.route('/ohlc/daily/<symbol>', methods=['GET'])
@api_endpoint
def get_daily_ohlc(symbol: str):
    """
    Get daily OHLC data for a symbol.

    Query Parameters:
        from_date: Start date, YYYY-MM-DD (optional, defaults to 30 days ago)
        to_date: End date, YYYY-MM-DD, inclusive (optional, defaults to today)
    """
    to_date = request.args.get('to_date') or _today().isoformat()
    from_date = request.args.get('from_date') or (_today() - timedelta(days=30)).isoformat()
    return _ohlc(symbol, DAILY, from_date, to_date)


@ohlc_bp.route('/ohlc/intraday/<symbol>', methods=['GET'])
@api_endpoint
def get_intraday_ohlc(symbol: str):
    """
    Get intraday OHLC data for a symbol.

    Query Parameters:
        interval: Candle size in minutes (1, 5, 15, 25, 60) - required
        from_date: Start date, YYYY-MM-DD (optional, defaults to to_date)
        to_date: End date, YYYY-MM-DD, inclusive (optional, defaults to today)

    At most 90 days per request.
    """
    interval = request.args.get('interval')
    if not interval:
        raise ApiError("interval parameter is required")
    to_date = request.args.get('to_date') or _today().isoformat()
    from_date = request.args.get('from_date') or to_date
    return _ohlc(symbol, interval, from_date, to_date)


@ohlc_bp.route('/ohlc/historical/<symbol>/<from_date>/<to_date>', methods=['GET'])
@api_endpoint
def get_historical_ohlc(symbol: str, from_date: str, to_date: str):
    """
    Get OHLC data for a symbol between two dates (inclusive).

    Query Parameters:
        interval: 'daily' (default) or minutes: 1, 5, 15, 25, 60 (at most 90 days per request)
    """
    return _ohlc(symbol, request.args.get('interval', DAILY), from_date, to_date)
