"""
Option Chain API routes for DhanHQ API Service.

Provides endpoints for option chain data, Greeks, expiry dates,
and strike-by-delta calculations.
"""

import logging
import time
from typing import Any, Dict

from flask import Blueprint, jsonify, request

from dhan_gateway.cache_manager import (
    cache_expiry_dates,
    cache_option_chain,
    cache_underlying_price,
    get_cached_expiry_dates,
    get_cached_option_chain,
    get_cached_underlying_price,
)
from dhan_gateway.database import log_api_request
from dhan_gateway.dhanhq_client import DhanHQError, dhanhq_client

# Setup logging
logger = logging.getLogger(__name__)

# Create blueprint
option_chain_bp = Blueprint('option_chain', __name__, url_prefix='/api/v1')


def _log_request(endpoint: str, params: Dict = None, response_status: int = None,
                response_time_ms: int = None, cache_hit: bool = False,
                error_message: str = None) -> None:
    """Log API request details."""
    try:
        log_api_request(
            endpoint=endpoint,
            method=request.method,
            request_params=params,
            response_status=response_status,
            response_time_ms=response_time_ms,
            cache_hit=cache_hit,
            error_message=error_message,
            dhanhq_api_call=not cache_hit
        )
    except Exception as e:
        logger.error(f"Failed to log request: {str(e)}")


def _validate_symbol(symbol: str) -> bool:
    """Validate if symbol is supported."""
    supported_symbols = ['NIFTY', 'BANKNIFTY', 'SENSEX', 'FINNIFTY']
    return symbol.upper() in supported_symbols


def _create_error_response(message: str, status_code: int = 400) -> tuple:
    """Create standardized error response."""
    return jsonify({
        'success': False,
        'error': message,
        'timestamp': time.time()
    }), status_code


def _create_success_response(data: Any, cache_hit: bool = False) -> tuple:
    """Create standardized success response."""
    response = {
        'success': True,
        'data': data,
        'cache_hit': cache_hit,
        'timestamp': time.time()
    }
    return jsonify(response), 200


@option_chain_bp.route('/option-chain/<symbol>', methods=['GET'])
def get_option_chain_current_expiry(symbol: str):
    """
    Get option chain data for the nearest expiry.

    Args:
        symbol: Trading symbol (NIFTY, BANKNIFTY, etc.)

    Returns:
        JSON response with option chain data
    """
    start_time = time.time()
    endpoint = f'/option-chain/{symbol}'
    params = {'symbol': symbol}

    try:
        # Validate symbol
        if not _validate_symbol(symbol):
            _log_request(endpoint, params, 400, error_message="Invalid symbol")
            return _create_error_response(f"Unsupported symbol: {symbol}")

        symbol = symbol.upper()

        # Get expiry dates first
        cached_expiries = get_cached_expiry_dates(symbol)
        if cached_expiries:
            expiry_dates = cached_expiries
            logger.debug(f"Using cached expiry dates for {symbol}")
        else:
            expiry_dates = dhanhq_client.get_expiry_list(symbol)
            if expiry_dates:
                cache_expiry_dates(symbol, expiry_dates)

        if not expiry_dates:
            response_time_ms = int((time.time() - start_time) * 1000)
            _log_request(endpoint, params, 404, response_time_ms, error_message="No expiry dates found")
            return _create_error_response(f"No expiry dates found for {symbol}")

        # Use nearest expiry
        nearest_expiry = expiry_dates[0]

        # Check cache first
        cached_data = get_cached_option_chain(symbol, nearest_expiry)
        if cached_data:
            response_time_ms = int((time.time() - start_time) * 1000)
            _log_request(endpoint, params, 200, response_time_ms, cache_hit=True)
            return _create_success_response(cached_data, cache_hit=True)

        # Fetch from DhanHQ API
        option_data = dhanhq_client.get_option_chain(symbol, nearest_expiry)

        # Cache the result
        cache_option_chain(symbol, nearest_expiry, option_data)

        response_time_ms = int((time.time() - start_time) * 1000)
        _log_request(endpoint, params, 200, response_time_ms, cache_hit=False)

        return _create_success_response(option_data, cache_hit=False)

    except DhanHQError as e:
        response_time_ms = int((time.time() - start_time) * 1000)
        _log_request(endpoint, params, 500, response_time_ms, error_message=str(e))
        return _create_error_response(f"DhanHQ API error: {str(e)}", 500)

    except Exception as e:
        response_time_ms = int((time.time() - start_time) * 1000)
        error_msg = f"Internal server error: {str(e)}"
        _log_request(endpoint, params, 500, response_time_ms, error_message=error_msg)
        logger.error(error_msg)
        return _create_error_response("Internal server error", 500)


@option_chain_bp.route('/option-chain/<symbol>/<expiry>', methods=['GET'])
def get_option_chain_specific_expiry(symbol: str, expiry: str):
    """
    Get option chain data for a specific expiry.

    Args:
        symbol: Trading symbol (NIFTY, BANKNIFTY, etc.)
        expiry: Expiry date in YYYY-MM-DD format

    Returns:
        JSON response with option chain data
    """
    start_time = time.time()
    endpoint = f'/option-chain/{symbol}/{expiry}'
    params = {'symbol': symbol, 'expiry': expiry}

    try:
        # Validate symbol
        if not _validate_symbol(symbol):
            _log_request(endpoint, params, 400, error_message="Invalid symbol")
            return _create_error_response(f"Unsupported symbol: {symbol}")

        symbol = symbol.upper()

        # Check cache first
        cached_data = get_cached_option_chain(symbol, expiry)
        if cached_data:
            response_time_ms = int((time.time() - start_time) * 1000)
            _log_request(endpoint, params, 200, response_time_ms, cache_hit=True)
            return _create_success_response(cached_data, cache_hit=True)

        # Fetch from DhanHQ API
        option_data = dhanhq_client.get_option_chain(symbol, expiry)

        # Cache the result
        cache_option_chain(symbol, expiry, option_data)

        response_time_ms = int((time.time() - start_time) * 1000)
        _log_request(endpoint, params, 200, response_time_ms, cache_hit=False)

        return _create_success_response(option_data, cache_hit=False)

    except DhanHQError as e:
        response_time_ms = int((time.time() - start_time) * 1000)
        _log_request(endpoint, params, 500, response_time_ms, error_message=str(e))
        return _create_error_response(f"DhanHQ API error: {str(e)}", 500)

    except Exception as e:
        response_time_ms = int((time.time() - start_time) * 1000)
        error_msg = f"Internal server error: {str(e)}"
        _log_request(endpoint, params, 500, response_time_ms, error_message=error_msg)
        logger.error(error_msg)
        return _create_error_response("Internal server error", 500)


@option_chain_bp.route('/strike-by-delta/<symbol>/<expiry>/<float:target_delta>/<option_type>', methods=['GET'])
def get_strike_by_delta(symbol: str, expiry: str, target_delta: float, option_type: str):
    """
    Find strike price closest to target delta.

    Args:
        symbol: Trading symbol (NIFTY, BANKNIFTY, etc.)
        expiry: Expiry date in YYYY-MM-DD format
        target_delta: Target delta value (0.5 for 50 delta)
        option_type: CE or PE

    Returns:
        JSON response with strike price and delta information
    """
    start_time = time.time()
    endpoint = f'/strike-by-delta/{symbol}/{expiry}/{target_delta}/{option_type}'
    params = {
        'symbol': symbol,
        'expiry': expiry,
        'target_delta': target_delta,
        'option_type': option_type
    }

    try:
        # Validate symbol
        if not _validate_symbol(symbol):
            _log_request(endpoint, params, 400, error_message="Invalid symbol")
            return _create_error_response(f"Unsupported symbol: {symbol}")

        # Validate option type
        if option_type.upper() not in ['CE', 'PE']:
            _log_request(endpoint, params, 400, error_message="Invalid option type")
            return _create_error_response("Option type must be CE or PE")

        # Validate delta range
        if not (0 < abs(target_delta) <= 1):
            _log_request(endpoint, params, 400, error_message="Invalid delta value")
            return _create_error_response("Delta must be between 0 and 1")

        symbol = symbol.upper()
        option_type = option_type.upper()

        # Find strike by delta
        strike_price = dhanhq_client.find_strike_by_delta(symbol, expiry, target_delta, option_type)

        if strike_price is None:
            response_time_ms = int((time.time() - start_time) * 1000)
            error_msg = f"No strike found for {target_delta} delta {option_type}"
            _log_request(endpoint, params, 404, response_time_ms, error_message=error_msg)
            return _create_error_response(error_msg, 404)

        # Get additional details from option chain
        option_data = dhanhq_client.get_option_chain(symbol, expiry)
        strike_details = None

        for strike in option_data.get('option_chain', []):
            if strike.get('strikePrice') == strike_price:
                option_info = strike.get(option_type.lower(), {})
                strike_details = {
                    'strike_price': strike_price,
                    'actual_delta': option_info.get('delta'),
                    'gamma': option_info.get('gamma'),
                    'theta': option_info.get('theta'),
                    'vega': option_info.get('vega'),
                    'last_price': option_info.get('lastPrice'),
                    'implied_volatility': option_info.get('impliedVolatility'),
                    'open_interest': option_info.get('openInterest'),
                    'volume': option_info.get('volume')
                }
                break

        result = {
            'symbol': symbol,
            'expiry': expiry,
            'target_delta': target_delta,
            'option_type': option_type,
            'strike_price': strike_price,
            'underlying_price': option_data.get('underlying_price'),
            'details': strike_details
        }

        response_time_ms = int((time.time() - start_time) * 1000)
        _log_request(endpoint, params, 200, response_time_ms, cache_hit=False)

        return _create_success_response(result, cache_hit=False)

    except DhanHQError as e:
        response_time_ms = int((time.time() - start_time) * 1000)
        _log_request(endpoint, params, 500, response_time_ms, error_message=str(e))
        return _create_error_response(f"DhanHQ API error: {str(e)}", 500)

    except Exception as e:
        response_time_ms = int((time.time() - start_time) * 1000)
        error_msg = f"Internal server error: {str(e)}"
        _log_request(endpoint, params, 500, response_time_ms, error_message=error_msg)
        logger.error(error_msg)
        return _create_error_response("Internal server error", 500)


@option_chain_bp.route('/expiry-dates/<symbol>', methods=['GET'])
def get_expiry_dates(symbol: str):
    """
    Get available expiry dates for a symbol.

    Args:
        symbol: Trading symbol (NIFTY, BANKNIFTY, etc.)

    Returns:
        JSON response with expiry dates
    """
    start_time = time.time()
    endpoint = f'/expiry-dates/{symbol}'
    params = {'symbol': symbol}

    try:
        # Validate symbol
        if not _validate_symbol(symbol):
            _log_request(endpoint, params, 400, error_message="Invalid symbol")
            return _create_error_response(f"Unsupported symbol: {symbol}")

        symbol = symbol.upper()

        # Check cache first
        cached_expiries = get_cached_expiry_dates(symbol)
        if cached_expiries:
            response_time_ms = int((time.time() - start_time) * 1000)
            _log_request(endpoint, params, 200, response_time_ms, cache_hit=True)
            result = {'symbol': symbol, 'expiry_dates': cached_expiries}
            return _create_success_response(result, cache_hit=True)

        # Fetch from DhanHQ API
        expiry_dates = dhanhq_client.get_expiry_list(symbol)

        # Cache the result
        if expiry_dates:
            cache_expiry_dates(symbol, expiry_dates)

        result = {'symbol': symbol, 'expiry_dates': expiry_dates}

        response_time_ms = int((time.time() - start_time) * 1000)
        _log_request(endpoint, params, 200, response_time_ms, cache_hit=False)

        return _create_success_response(result, cache_hit=False)

    except DhanHQError as e:
        response_time_ms = int((time.time() - start_time) * 1000)
        _log_request(endpoint, params, 500, response_time_ms, error_message=str(e))
        return _create_error_response(f"DhanHQ API error: {str(e)}", 500)

    except Exception as e:
        response_time_ms = int((time.time() - start_time) * 1000)
        error_msg = f"Internal server error: {str(e)}"
        _log_request(endpoint, params, 500, response_time_ms, error_message=error_msg)
        logger.error(error_msg)
        return _create_error_response("Internal server error", 500)


@option_chain_bp.route('/underlying-price/<symbol>', methods=['GET'])
def get_underlying_price(symbol: str):
    """
    Get current underlying price for a symbol.

    Args:
        symbol: Trading symbol (NIFTY, BANKNIFTY, etc.)

    Returns:
        JSON response with underlying price
    """
    start_time = time.time()
    endpoint = f'/underlying-price/{symbol}'
    params = {'symbol': symbol}

    try:
        # Validate symbol
        if not _validate_symbol(symbol):
            _log_request(endpoint, params, 400, error_message="Invalid symbol")
            return _create_error_response(f"Unsupported symbol: {symbol}")

        symbol = symbol.upper()

        # Check cache first (short TTL for price data)
        cached_price = get_cached_underlying_price(symbol)
        if cached_price is not None:
            response_time_ms = int((time.time() - start_time) * 1000)
            _log_request(endpoint, params, 200, response_time_ms, cache_hit=True)
            result = {'symbol': symbol, 'price': cached_price}
            return _create_success_response(result, cache_hit=True)

        # Get nearest expiry for option chain call
        expiry_dates = dhanhq_client.get_expiry_list(symbol)
        if not expiry_dates:
            response_time_ms = int((time.time() - start_time) * 1000)
            error_msg = f"No expiry dates found for {symbol}"
            _log_request(endpoint, params, 404, response_time_ms, error_message=error_msg)
            return _create_error_response(error_msg, 404)

        # Get option chain data (which includes underlying price)
        option_data = dhanhq_client.get_option_chain(symbol, expiry_dates[0])
        underlying_price = option_data.get('underlying_price', 0)

        # Cache the price
        if underlying_price > 0:
            cache_underlying_price(symbol, underlying_price)

        result = {'symbol': symbol, 'price': underlying_price}

        response_time_ms = int((time.time() - start_time) * 1000)
        _log_request(endpoint, params, 200, response_time_ms, cache_hit=False)

        return _create_success_response(result, cache_hit=False)

    except DhanHQError as e:
        response_time_ms = int((time.time() - start_time) * 1000)
        _log_request(endpoint, params, 500, response_time_ms, error_message=str(e))
        return _create_error_response(f"DhanHQ API error: {str(e)}", 500)

    except Exception as e:
        response_time_ms = int((time.time() - start_time) * 1000)
        error_msg = f"Internal server error: {str(e)}"
        _log_request(endpoint, params, 500, response_time_ms, error_message=error_msg)
        logger.error(error_msg)
        return _create_error_response("Internal server error", 500)
