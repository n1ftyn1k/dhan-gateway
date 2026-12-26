"""Shared plumbing for the market-data API routes."""

import logging
import threading
import time
from datetime import date, datetime
from functools import wraps
from typing import Any, Callable, Optional, Tuple

from flask import g, jsonify, request

from dhan_gateway.database import log_api_request
from dhan_gateway.dhanhq_client import DhanHQError, DhanHQRateLimitError, DhanHQTokenError
from dhan_gateway.instruments import instrument_master
from dhan_gateway.metrics import count_cache_lookup

logger = logging.getLogger(__name__)


class ApiError(Exception):
    """A client-facing error: the message is returned to the caller as-is."""

    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def parse_date(value: str, name: str) -> date:
    try:
        return datetime.strptime(value, '%Y-%m-%d').date()
    except ValueError:
        raise ApiError(f"{name} must be in YYYY-MM-DD format") from None


def require_symbol(symbol: str, options: bool = False) -> str:
    """Return Dhan's canonical symbol for an index or F&O stock, or raise a 404.

    Args:
        options: the route needs an option chain; underlyings without listed options are a 400.
    """
    instrument = instrument_master.lookup(symbol)
    if instrument is None:
        suggestions = instrument_master.suggest(symbol)
        hint = f" Did you mean: {', '.join(suggestions)}?" if suggestions else ""
        raise ApiError(f"Unknown symbol: {symbol}.{hint} Search with GET /api/v1/symbols?q=", 404)
    if options and not instrument.has_options:
        raise ApiError(f"{instrument.symbol} has no listed options; candles are available under /api/v1/ohlc/")
    return instrument.symbol


def api_endpoint(view: Callable) -> Callable:
    """Wrap a view that returns data (or raises) in the standard JSON envelope.

    Clients only ever see ApiError messages or a generic string; upstream and
    internal error detail goes to the server log and the request log.
    The view reports cache use by setting `g.cache_hit`.
    """
    @wraps(view)
    def wrapper(**kwargs):
        start_time = time.time()
        g.cache_hit = False
        detail = None
        headers = {}
        try:
            data = view(**kwargs)
            status, error = 200, None
        except ApiError as e:
            status, error, detail = e.status_code, e.message, e.message
        except DhanHQTokenError as e:
            status, error, detail = 503, "No valid DhanHQ access token. Renew it and retry.", str(e)
        except DhanHQRateLimitError as e:
            status, error, detail = 429, str(e), str(e)
            headers['Retry-After'] = str(e.retry_after)
        except DhanHQError as e:
            status, error, detail = 500, "DhanHQ API request failed", str(e)
            logger.error(f"{request.path}: {detail}")
        except Exception as e:
            status, error, detail = 500, "Internal server error", type(e).__name__
            logger.error(f"{request.path}: unexpected {detail}")

        try:
            log_api_request(
                endpoint=request.path.removeprefix('/api/v1'),
                method=request.method,
                request_params={**kwargs, **request.args.to_dict()},
                response_status=status,
                response_time_ms=int((time.time() - start_time) * 1000),
                cache_hit=g.cache_hit,
                error_message=detail,
                dhanhq_api_call=status == 200 and not g.cache_hit,
            )
        except Exception as e:
            logger.error(f"Failed to log request ({type(e).__name__})")

        if error is not None:
            return jsonify({'success': False, 'error': error, 'timestamp': time.time()}), status, headers
        return jsonify({'success': True, 'data': data, 'cache_hit': g.cache_hit, 'timestamp': time.time()}), 200

    return wrapper


_flight_locks = {}
_flight_locks_guard = threading.Lock()


def cached_fetch(key: str, read_cache: Callable[[], Optional[Any]], fetch: Callable[[], Any],
                 write_cache: Callable[[Any], Any]) -> Tuple[Any, bool]:
    """Read through the cache; concurrent misses for the same key make one upstream call.

    Args:
        key: '<kind of data>:<symbol>...', as in 'option_chain:NIFTY:2026-12-29'.

    Returns:
        (data, cache_hit)
    """
    data_type = key.partition(':')[0]
    cached = read_cache()
    if cached:
        count_cache_lookup(data_type, hit=True)
        return cached, True

    with _flight_locks_guard:
        lock = _flight_locks.setdefault(key, threading.Lock())
    with lock:
        # Another request may have filled the cache while this one waited
        cached = read_cache()
        count_cache_lookup(data_type, hit=bool(cached))
        if cached:
            return cached, True
        data = fetch()
        if data:
            write_cache(data)
        # Whoever still waits holds the lock object; later requests find the cache filled
        with _flight_locks_guard:
            _flight_locks.pop(key, None)
        return data, False
