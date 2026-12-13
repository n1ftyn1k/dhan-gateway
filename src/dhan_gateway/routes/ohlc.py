"""
OHLC Data API routes for DhanHQ API Service.

Provides endpoints for historical and intraday OHLC data.
"""

import logging
import time
from datetime import datetime, timedelta
from typing import Any, Dict
from zoneinfo import ZoneInfo

from flask import Blueprint, jsonify, request

from dhan_gateway.cache_manager import cache_ohlc_data, get_cached_ohlc_data
from dhan_gateway.config import get_config
from dhan_gateway.database import log_api_request
from dhan_gateway.dhanhq_client import DhanHQError, dhanhq_client

# Setup logging
logger = logging.getLogger(__name__)

# Create blueprint
ohlc_bp = Blueprint('ohlc', __name__, url_prefix='/api/v1')


def _today() -> datetime:
    """Now in the configured market timezone (the container clock is usually UTC)."""
    return datetime.now(ZoneInfo(get_config().TIMEZONE))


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


def _validate_date_format(date_str: str) -> bool:
    """Validate date format (YYYY-MM-DD)."""
    try:
        datetime.strptime(date_str, '%Y-%m-%d')
        return True
    except ValueError:
        return False


def _validate_interval(interval: str) -> bool:
    """Validate interval for intraday data."""
    valid_intervals = ['1', '5', '15', '25', '60']
    return interval in valid_intervals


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


@ohlc_bp.route('/ohlc/daily/<symbol>', methods=['GET'])
def get_daily_ohlc(symbol: str):
    """
    Get daily OHLC data for a symbol.

    Query Parameters:
        from_date: Start date in YYYY-MM-DD format (optional, defaults to 30 days ago)
        to_date: End date in YYYY-MM-DD format (optional, defaults to today)

    Args:
        symbol: Trading symbol (NIFTY, BANKNIFTY, etc.)

    Returns:
        JSON response with daily OHLC data
    """
    start_time = time.time()
    endpoint = f'/ohlc/daily/{symbol}'

    # Get query parameters
    from_date = request.args.get('from_date')
    to_date = request.args.get('to_date')

    # Set defaults if not provided
    if not to_date:
        to_date = _today().strftime('%Y-%m-%d')
    if not from_date:
        from_date = (_today() - timedelta(days=30)).strftime('%Y-%m-%d')

    params = {
        'symbol': symbol,
        'from_date': from_date,
        'to_date': to_date,
        'interval': 'daily'
    }

    try:
        # Validate symbol
        if not _validate_symbol(symbol):
            _log_request(endpoint, params, 400, error_message="Invalid symbol")
            return _create_error_response(f"Unsupported symbol: {symbol}")

        # Validate dates
        if not _validate_date_format(from_date):
            _log_request(endpoint, params, 400, error_message="Invalid from_date format")
            return _create_error_response("from_date must be in YYYY-MM-DD format")

        if not _validate_date_format(to_date):
            _log_request(endpoint, params, 400, error_message="Invalid to_date format")
            return _create_error_response("to_date must be in YYYY-MM-DD format")

        symbol = symbol.upper()

        # Check cache first
        cached_data = get_cached_ohlc_data(symbol, 'daily', from_date, to_date)
        if cached_data:
            response_time_ms = int((time.time() - start_time) * 1000)
            _log_request(endpoint, params, 200, response_time_ms, cache_hit=True)
            result = {
                'symbol': symbol,
                'interval': 'daily',
                'from_date': from_date,
                'to_date': to_date,
                'data': cached_data
            }
            return _create_success_response(result, cache_hit=True)

        # Fetch from DhanHQ API
        ohlc_data = dhanhq_client.get_historical_data(symbol, from_date, to_date, interval=None)

        # Cache the result
        if ohlc_data:
            cache_ohlc_data(symbol, 'daily', from_date, to_date, ohlc_data)

        result = {
            'symbol': symbol,
            'interval': 'daily',
            'from_date': from_date,
            'to_date': to_date,
            'count': len(ohlc_data),
            'data': ohlc_data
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


@ohlc_bp.route('/ohlc/intraday/<symbol>', methods=['GET'])
def get_intraday_ohlc(symbol: str):
    """
    Get intraday OHLC data for a symbol.

    Query Parameters:
        interval: Time interval (1, 5, 15, 25, 60 minutes) - required
        from_date: Start date in YYYY-MM-DD format (optional, defaults to today)
        to_date: End date in YYYY-MM-DD format (optional, defaults to today)

    Args:
        symbol: Trading symbol (NIFTY, BANKNIFTY, etc.)

    Returns:
        JSON response with intraday OHLC data
    """
    start_time = time.time()
    endpoint = f'/ohlc/intraday/{symbol}'

    # Get query parameters
    interval = request.args.get('interval')
    from_date = request.args.get('from_date')
    to_date = request.args.get('to_date')

    # Set defaults if not provided
    if not to_date:
        to_date = _today().strftime('%Y-%m-%d')
    if not from_date:
        from_date = to_date  # Default to same day for intraday

    params = {
        'symbol': symbol,
        'interval': interval,
        'from_date': from_date,
        'to_date': to_date
    }

    try:
        # Validate required parameters
        if not interval:
            _log_request(endpoint, params, 400, error_message="Missing interval parameter")
            return _create_error_response("interval parameter is required")

        # Validate symbol
        if not _validate_symbol(symbol):
            _log_request(endpoint, params, 400, error_message="Invalid symbol")
            return _create_error_response(f"Unsupported symbol: {symbol}")

        # Validate interval
        if not _validate_interval(interval):
            _log_request(endpoint, params, 400, error_message="Invalid interval")
            return _create_error_response("interval must be one of: 1, 5, 15, 25, 60 (minutes)")

        # Validate dates
        if not _validate_date_format(from_date):
            _log_request(endpoint, params, 400, error_message="Invalid from_date format")
            return _create_error_response("from_date must be in YYYY-MM-DD format")

        if not _validate_date_format(to_date):
            _log_request(endpoint, params, 400, error_message="Invalid to_date format")
            return _create_error_response("to_date must be in YYYY-MM-DD format")

        symbol = symbol.upper()

        # Check cache first
        cached_data = get_cached_ohlc_data(symbol, f"{interval}min", from_date, to_date)
        if cached_data:
            response_time_ms = int((time.time() - start_time) * 1000)
            _log_request(endpoint, params, 200, response_time_ms, cache_hit=True)
            result = {
                'symbol': symbol,
                'interval': f"{interval} minutes",
                'from_date': from_date,
                'to_date': to_date,
                'data': cached_data
            }
            return _create_success_response(result, cache_hit=True)

        # Fetch from DhanHQ API
        ohlc_data = dhanhq_client.get_historical_data(symbol, from_date, to_date, interval=interval)

        # Cache the result
        if ohlc_data:
            cache_ohlc_data(symbol, f"{interval}min", from_date, to_date, ohlc_data)

        result = {
            'symbol': symbol,
            'interval': f"{interval} minutes",
            'from_date': from_date,
            'to_date': to_date,
            'count': len(ohlc_data),
            'data': ohlc_data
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


@ohlc_bp.route('/ohlc/historical/<symbol>/<from_date>/<to_date>', methods=['GET'])
def get_historical_ohlc(symbol: str, from_date: str, to_date: str):
    """
    Get historical OHLC data for a symbol between specific dates.

    Query Parameters:
        interval: Time interval (optional, defaults to daily)
                 For intraday: 1, 5, 15, 25, 60 (minutes)
                 For daily: omit or use 'daily'

    Args:
        symbol: Trading symbol (NIFTY, BANKNIFTY, etc.)
        from_date: Start date in YYYY-MM-DD format
        to_date: End date in YYYY-MM-DD format

    Returns:
        JSON response with historical OHLC data
    """
    start_time = time.time()
    endpoint = f'/ohlc/historical/{symbol}/{from_date}/{to_date}'

    # Get query parameters
    interval = request.args.get('interval', 'daily')

    params = {
        'symbol': symbol,
        'from_date': from_date,
        'to_date': to_date,
        'interval': interval
    }

    try:
        # Validate symbol
        if not _validate_symbol(symbol):
            _log_request(endpoint, params, 400, error_message="Invalid symbol")
            return _create_error_response(f"Unsupported symbol: {symbol}")

        # Validate dates
        if not _validate_date_format(from_date):
            _log_request(endpoint, params, 400, error_message="Invalid from_date format")
            return _create_error_response("from_date must be in YYYY-MM-DD format")

        if not _validate_date_format(to_date):
            _log_request(endpoint, params, 400, error_message="Invalid to_date format")
            return _create_error_response("to_date must be in YYYY-MM-DD format")

        # Validate interval
        if interval != 'daily' and not _validate_interval(interval):
            _log_request(endpoint, params, 400, error_message="Invalid interval")
            return _create_error_response("interval must be 'daily' or one of: 1, 5, 15, 25, 60 (minutes)")

        symbol = symbol.upper()

        # Determine cache key interval
        cache_interval = interval if interval != 'daily' else 'daily'
        if interval != 'daily':
            cache_interval = f"{interval}min"

        # Check cache first
        cached_data = get_cached_ohlc_data(symbol, cache_interval, from_date, to_date)
        if cached_data:
            response_time_ms = int((time.time() - start_time) * 1000)
            _log_request(endpoint, params, 200, response_time_ms, cache_hit=True)
            result = {
                'symbol': symbol,
                'interval': f"{interval} minutes" if interval != 'daily' else 'daily',
                'from_date': from_date,
                'to_date': to_date,
                'data': cached_data
            }
            return _create_success_response(result, cache_hit=True)

        # Fetch from DhanHQ API
        api_interval = None if interval == 'daily' else interval
        ohlc_data = dhanhq_client.get_historical_data(symbol, from_date, to_date, interval=api_interval)

        # Cache the result
        if ohlc_data:
            cache_ohlc_data(symbol, cache_interval, from_date, to_date, ohlc_data)

        result = {
            'symbol': symbol,
            'interval': f"{interval} minutes" if interval != 'daily' else 'daily',
            'from_date': from_date,
            'to_date': to_date,
            'count': len(ohlc_data),
            'data': ohlc_data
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
