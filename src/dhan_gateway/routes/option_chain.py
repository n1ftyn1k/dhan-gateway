"""
Option Chain API routes for dhan-gateway.

Provides endpoints for option chain data, Greeks, expiry dates,
and strike-by-delta calculations. Every endpoint reads through the same
cached option chain, so they share one upstream call per symbol and expiry.
"""

import logging
import math
from typing import Any, Dict, List, Tuple

from flask import Blueprint, g

from dhan_gateway.cache_manager import (
    cache_expiry_dates,
    cache_option_chain,
    cache_underlying_price,
    get_cached_expiry_dates,
    get_cached_option_chain,
    get_cached_underlying_price,
)
from dhan_gateway.dhanhq_client import dhanhq_client, pick_strike_by_delta
from dhan_gateway.metrics import count_cache_lookup
from dhan_gateway.routes._common import ApiError, api_endpoint, cached_fetch, parse_date, require_symbol

# Setup logging
logger = logging.getLogger(__name__)

# Create blueprint
option_chain_bp = Blueprint('option_chain', __name__, url_prefix='/api/v1')


def _expiry_dates(symbol: str) -> Tuple[List[str], bool]:
    """Expiry dates for a symbol, from cache when possible."""
    return cached_fetch(
        f"expiry_dates:{symbol}",
        lambda: get_cached_expiry_dates(symbol),
        lambda: dhanhq_client.get_expiry_list(symbol),
        lambda dates: cache_expiry_dates(symbol, dates),
    )


def _option_chain(symbol: str, expiry: str) -> Tuple[Dict[str, Any], bool]:
    """Option chain for a symbol and expiry, from cache when possible."""
    return cached_fetch(
        f"option_chain:{symbol}:{expiry}",
        lambda: get_cached_option_chain(symbol, expiry),
        lambda: dhanhq_client.get_option_chain(symbol, expiry),
        lambda chain: cache_option_chain(symbol, expiry, chain),
    )


def _nearest_expiry(symbol: str) -> str:
    expiry_dates, _ = _expiry_dates(symbol)
    if not expiry_dates:
        raise ApiError(f"No expiry dates found for {symbol}", 404)
    return expiry_dates[0]


@option_chain_bp.route('/option-chain/<symbol>', methods=['GET'])
@api_endpoint
def get_option_chain_current_expiry(symbol: str):
    """Get option chain data for the nearest expiry."""
    symbol = require_symbol(symbol, options=True)
    option_data, g.cache_hit = _option_chain(symbol, _nearest_expiry(symbol))
    return option_data


@option_chain_bp.route('/option-chain/<symbol>/<expiry>', methods=['GET'])
@api_endpoint
def get_option_chain_specific_expiry(symbol: str, expiry: str):
    """Get option chain data for a specific expiry (YYYY-MM-DD)."""
    symbol = require_symbol(symbol, options=True)
    option_data, g.cache_hit = _option_chain(symbol, parse_date(expiry, 'expiry').isoformat())
    return option_data


@option_chain_bp.route('/strike-by-delta/<symbol>/<expiry>/<target_delta>/<option_type>', methods=['GET'])
@api_endpoint
def get_strike_by_delta(symbol: str, expiry: str, target_delta: str, option_type: str):
    """
    Find the strike whose delta is closest to the target.

    Args:
        symbol: Trading symbol (NIFTY, BANKNIFTY, etc.)
        expiry: Expiry date in YYYY-MM-DD format
        target_delta: Decimal delta, 0 < |delta| <= 1 (0.5 is "50 delta"); the sign is ignored
        option_type: CE or PE
    """
    symbol = require_symbol(symbol, options=True)
    expiry = parse_date(expiry, 'expiry').isoformat()

    option_type = option_type.upper()
    if option_type not in ('CE', 'PE'):
        raise ApiError("Option type must be CE or PE")

    try:
        delta = float(target_delta)
    except ValueError:
        raise ApiError("Delta must be a decimal number, e.g. 0.3") from None
    if not math.isfinite(delta) or not 0 < abs(delta) <= 1:
        raise ApiError("Delta must be a decimal between 0 and 1, e.g. 0.3 (not 30)")

    option_data, g.cache_hit = _option_chain(symbol, expiry)
    strike = pick_strike_by_delta(option_data.get('option_chain', []), delta, option_type)
    if strike is None:
        raise ApiError(f"No strike found for {delta} delta {option_type}", 404)

    option_info = strike[option_type.lower()]
    return {
        'symbol': symbol,
        'expiry': expiry,
        'target_delta': delta,
        'option_type': option_type,
        'strike_price': strike['strikePrice'],
        'underlying_price': option_data.get('underlying_price'),
        'details': {
            'strike_price': strike['strikePrice'],
            'actual_delta': option_info.get('delta'),
            'gamma': option_info.get('gamma'),
            'theta': option_info.get('theta'),
            'vega': option_info.get('vega'),
            'last_price': option_info.get('lastPrice'),
            'implied_volatility': option_info.get('impliedVolatility'),
            'open_interest': option_info.get('openInterest'),
            'volume': option_info.get('volume')
        }
    }


@option_chain_bp.route('/expiry-dates/<symbol>', methods=['GET'])
@api_endpoint
def get_expiry_dates(symbol: str):
    """Get available expiry dates for a symbol."""
    symbol = require_symbol(symbol, options=True)
    expiry_dates, g.cache_hit = _expiry_dates(symbol)
    return {'symbol': symbol, 'expiry_dates': expiry_dates}


@option_chain_bp.route('/underlying-price/<symbol>', methods=['GET'])
@api_endpoint
def get_underlying_price(symbol: str):
    """
    Get the underlying price for a symbol.

    The price comes with the option chain, so this reuses the cached chain for
    the nearest expiry instead of spending another upstream call: it can be up
    to CACHE_OPTION_CHAIN_TTL seconds old.
    """
    symbol = require_symbol(symbol, options=True)

    cached_price = get_cached_underlying_price(symbol)
    count_cache_lookup('underlying_price', hit=cached_price is not None)
    if cached_price is not None:
        g.cache_hit = True
        return {'symbol': symbol, 'price': cached_price}

    option_data, g.cache_hit = _option_chain(symbol, _nearest_expiry(symbol))
    underlying_price = option_data.get('underlying_price', 0)
    if underlying_price > 0:
        cache_underlying_price(symbol, underlying_price)

    return {'symbol': symbol, 'price': underlying_price}
