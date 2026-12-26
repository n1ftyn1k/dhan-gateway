"""
DhanHQ Client wrapper for dhan-gateway.

Provides a clean interface to DhanHQ broker API with automatic token management,
rate limiting, retries, and error handling.
"""

import logging
import time
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

import requests

from dhan_gateway import demo
from dhan_gateway.config import get_config
from dhan_gateway.database import log_api_request
from dhan_gateway.instruments import instrument_master
from dhan_gateway.metrics import upstream_request
from dhan_gateway.ratelimit import DailyLimitExceeded, RateLimiter, bucket_for
from dhan_gateway.ratelimit import limiters as _shared_limiters
from dhan_gateway.token_manager import token_manager

# Setup logging
logger = logging.getLogger(__name__)

# Configuration
config = get_config()


class DhanHQError(Exception):
    """Custom exception for DhanHQ API errors."""
    pass


class DhanHQTokenError(DhanHQError):
    """No usable access token: none stored, or Dhan rejected it."""
    pass


class DhanHQRateLimitError(DhanHQError):
    """A daily upstream request cap is used up; the message is safe to show to clients."""

    def __init__(self, message: str, retry_after: int):
        super().__init__(message)
        # Seconds until the cap resets
        self.retry_after = retry_after


def pick_strike_by_delta(option_chain: List[Dict[str, Any]], target_delta: float,
                         option_type: str) -> Optional[Dict[str, Any]]:
    """
    Find the strike whose delta is closest to the target.

    Args:
        option_chain: The `option_chain` list returned by get_option_chain()
        target_delta: Target delta; the sign is ignored (0.3 and -0.3 are the same request)
        option_type: "CE" for call or "PE" for put

    Returns:
        The matching strike entry, or None. Strikes with a missing or zero delta
        (Dhan sends no greeks for illiquid strikes) are never selected.
    """
    side = option_type.lower()
    target = -abs(target_delta) if side == "pe" else abs(target_delta)

    best = None
    best_diff = float('inf')
    for strike in option_chain:
        delta = (strike.get(side) or {}).get("delta")
        if not delta:
            continue
        diff = abs(float(delta) - target)
        if diff < best_diff:
            best_diff = diff
            best = strike
    return best


def _quote(leg: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Map one side of a strike to the gateway's field names; values Dhan omits or sends as null become 0."""
    leg = leg or {}
    greeks = leg.get("greeks") or {}
    return {
        "delta": greeks.get("delta") or 0,
        "gamma": greeks.get("gamma") or 0,
        "theta": greeks.get("theta") or 0,
        "vega": greeks.get("vega") or 0,
        "lastPrice": leg.get("last_price") or 0,
        "averagePrice": leg.get("average_price") or 0,
        "impliedVolatility": leg.get("implied_volatility") or 0,
        "openInterest": leg.get("oi") or 0,
        "previousOpenInterest": leg.get("previous_oi") or 0,
        "previousVolume": leg.get("previous_volume") or 0,
        "volume": leg.get("volume") or 0,
        "securityId": leg.get("security_id"),
        "topBidPrice": leg.get("top_bid_price") or 0,
        "topBidQuantity": leg.get("top_bid_quantity") or 0,
        "topAskPrice": leg.get("top_ask_price") or 0,
        "topAskQuantity": leg.get("top_ask_quantity") or 0,
    }


class DhanHQClient:
    """
    DhanHQ API client with automatic token management and rate limiting.

    Handles authentication, rate limiting, and error handling for DhanHQ API calls.
    Each Dhan API category has its own limiter (see dhan_gateway.ratelimit).
    """

    def __init__(self, limiters: Optional[Dict[str, RateLimiter]] = None):
        self.base_url = config.DHANHQ_BASE_URL
        self.client_id = config.DHANHQ_CLIENT_ID
        self._limiters = limiters if limiters is not None else _shared_limiters

    def _wait_for_rate_limit(self, endpoint: str, data: Optional[Dict[str, Any]] = None):
        """Wait on the limiter of the endpoint's bucket (serialised across request threads)."""
        scrip = (data or {}).get("UnderlyingScrip")
        try:
            waited = self._limiters[bucket_for(endpoint)].acquire(None if scrip is None else str(scrip))
        except DailyLimitExceeded as e:
            raise DhanHQRateLimitError(str(e), e.retry_after) from None
        if waited:
            logger.debug(f"Rate limiting {endpoint}: waited {waited:.2f} seconds")

    def _send(self, method: str, endpoint: str, data: Optional[Dict[str, Any]],
              headers: Dict[str, str]) -> requests.Response | demo.DemoResponse:
        """Send one HTTP request to Dhan; in demo mode, make up the answer."""
        if config.DEMO:
            return demo.respond(endpoint, data)
        url = f"{self.base_url}{endpoint}"
        if method.upper() == "GET":
            return requests.get(url, headers=headers, params=data, timeout=30)
        return requests.post(url, json=data, headers=headers, timeout=30)

    def _make_request(self, endpoint: str, data: Dict[str, Any] = None,
                     method: str = "POST", max_retries: int = 3) -> Dict[str, Any]:
        """
        Make authenticated API request to DhanHQ.

        Args:
            endpoint: API endpoint path
            data: Request payload (for POST requests)
            method: HTTP method (GET or POST)
            max_retries: Maximum number of retry attempts

        Returns:
            API response as dictionary

        Raises:
            DhanHQError: For API errors or failures
        """
        # Get valid token
        access_token = token_manager.get_valid_token()
        if not access_token:
            raise DhanHQTokenError("No valid access token available")

        headers = {
            'access-token': access_token,
            'client-id': self.client_id,
            'Content-Type': 'application/json'
        }

        for attempt in range(max_retries):
            # Inside the loop: retries count against Dhan's rate limit too
            self._wait_for_rate_limit(endpoint, data)
            try:
                logger.debug(f"DhanHQ API request to {endpoint} (attempt {attempt + 1}/{max_retries})")
                start_time = time.time()

                with upstream_request(endpoint) as call:
                    response = self._send(method, endpoint, data, headers)
                    call.status = response.status_code

                response_time_ms = int((time.time() - start_time) * 1000)

                # Log the API request
                log_api_request(
                    endpoint=endpoint,
                    method=method,
                    request_params=data,
                    response_status=response.status_code,
                    response_time_ms=response_time_ms,
                    dhanhq_api_call=True
                )

                # Check HTTP status
                if response.status_code == 200:
                    try:
                        result = response.json()
                        logger.debug(f"DhanHQ API call successful on attempt {attempt + 1}")
                        return result
                    except ValueError as e:
                        logger.error(f"Failed to parse JSON response: {e}")
                        if attempt == max_retries - 1:
                            raise DhanHQError("Invalid JSON response from API") from None
                        continue

                elif response.status_code == 401:
                    # Retrying with the same token cannot succeed
                    logger.error("Authentication failed: DhanHQ rejected the access token")
                    raise DhanHQTokenError("DhanHQ rejected the access token")

                elif response.status_code == 429:
                    logger.warning("Rate limit hit, waiting before retry...")
                    time.sleep(5)  # Wait longer for rate limit
                    continue

                else:
                    error_msg = f"API request failed with status {response.status_code}"
                    logger.warning(f"{error_msg}: {response.text[:200]}")

                    if attempt == max_retries - 1:
                        raise DhanHQError(error_msg)
                    continue

            except requests.exceptions.Timeout:
                logger.warning(f"API timeout on attempt {attempt + 1}")
                if attempt == max_retries - 1:
                    raise DhanHQError(f"API timeout after {max_retries} attempts") from None
                continue

            except requests.exceptions.ConnectionError:
                logger.warning(f"Connection error on attempt {attempt + 1}")
                if attempt == max_retries - 1:
                    raise DhanHQError(f"Connection failed after {max_retries} attempts") from None
                continue

            except requests.exceptions.RequestException as e:
                logger.warning(f"Request failed on attempt {attempt + 1} ({type(e).__name__})")
                if attempt == max_retries - 1:
                    raise DhanHQError(f"Request failed after {max_retries} attempts") from e
                continue

        raise DhanHQError(f"Request failed after {max_retries} attempts")

    def get_security_id(self, symbol: str) -> Optional[Tuple[str, str, str]]:
        """
        Get security ID, segment, and instrument type for a given symbol.

        Args:
            symbol: Underlying symbol (e.g., "NIFTY", "BANKNIFTY", "RELIANCE")

        Returns:
            Tuple of (security_id, segment, instrument) or None if not found
        """
        return instrument_master.resolve(symbol)

    def get_expiry_list(self, symbol: str) -> List[str]:
        """
        Get list of available expiry dates for a symbol.

        Args:
            symbol: Trading symbol (e.g., "NIFTY", "BANKNIFTY")

        Returns:
            List of expiry dates in YYYY-MM-DD format

        Raises:
            DhanHQError: If API call fails or symbol not supported
        """
        security_info = self.get_security_id(symbol)
        if not security_info:
            raise DhanHQError(f"Symbol {symbol} not supported")

        security_id, segment, instrument_type = security_info

        try:
            response = self._make_request(
                "/optionchain/expirylist",
                {
                    "UnderlyingScrip": int(security_id),
                    "UnderlyingSeg": segment
                }
            )

            # Extract expiry dates from response
            expiry_list = []
            if isinstance(response, dict):
                if "data" in response:
                    expiry_data = response["data"]
                    if isinstance(expiry_data, dict) and "expiryList" in expiry_data:
                        expiry_list = expiry_data["expiryList"]
                    elif isinstance(expiry_data, list):
                        expiry_list = expiry_data
                elif "expiryList" in response:
                    expiry_list = response["expiryList"]
                elif isinstance(response, list):
                    expiry_list = response
            elif isinstance(response, list):
                expiry_list = response

            if not expiry_list:
                logger.warning(f"No expiry dates found for {symbol}")
                return []

            # Convert expiry dates to standard format
            formatted_expiries = []
            for expiry in expiry_list:
                if isinstance(expiry, str):
                    formatted_expiries.append(expiry)
                elif isinstance(expiry, dict):
                    expiry_date = expiry.get("expiryDate") or expiry.get("date") or expiry.get("expiry")
                    if expiry_date:
                        formatted_expiries.append(expiry_date)

            logger.debug(f"Found {len(formatted_expiries)} expiry dates for {symbol}")
            return formatted_expiries

        except DhanHQError:
            raise
        except Exception as e:
            raise DhanHQError(f"Failed to get expiry list for {symbol}: {str(e)}") from e

    def get_option_chain(self, symbol: str, expiry_date: str) -> Dict[str, Any]:
        """
        Get option chain data with Greeks for a symbol and expiry.

        Args:
            symbol: Trading symbol (e.g., "NIFTY", "BANKNIFTY")
            expiry_date: Expiry date in YYYY-MM-DD format

        Returns:
            Option chain data with Greeks information

        Raises:
            DhanHQError: If API call fails or symbol not supported
        """
        security_info = self.get_security_id(symbol)
        if not security_info:
            raise DhanHQError(f"Symbol {symbol} not supported")

        security_id, segment, instrument_type = security_info

        try:
            response = self._make_request(
                "/optionchain",
                {
                    "UnderlyingScrip": int(security_id),
                    "UnderlyingSeg": segment,
                    "Expiry": expiry_date
                }
            )

            # Validate response structure
            if not isinstance(response, dict) or "data" not in response:
                raise DhanHQError("Invalid response structure from DhanHQ")

            option_data = response["data"]

            # Extract underlying price
            underlying_price = option_data.get("last_price") or 0

            # Extract option chain
            raw_option_chain = option_data.get("oc", {})
            if not raw_option_chain:
                logger.warning("No option chain found in response")
                raise DhanHQError("No option chain data found")

            # Convert DhanHQ format to standard format
            option_chain = []
            for strike_key, strike_data in raw_option_chain.items():
                try:
                    strike_price = float(strike_key)

                    option_entry = {
                        "strikePrice": strike_price,
                        "ce": _quote(strike_data.get("ce")),
                        "pe": _quote(strike_data.get("pe")),
                    }

                    option_chain.append(option_entry)

                except (ValueError, TypeError) as e:
                    logger.warning(f"Error parsing strike {strike_key}: {e}")
                    continue

            # Sort by strike price
            option_chain.sort(key=lambda x: x["strikePrice"])

            logger.debug(f"Retrieved option chain with {len(option_chain)} strikes for {symbol} {expiry_date}")

            return {
                "underlying_price": underlying_price,
                "option_chain": option_chain,
                "symbol": symbol,
                "expiry": expiry_date,
                "timestamp": datetime.now().isoformat()
            }

        except DhanHQError:
            raise
        except Exception as e:
            raise DhanHQError(f"Failed to get option chain for {symbol} {expiry_date}: {str(e)}") from e

    def get_historical_data(self, symbol: str, from_date: str, to_date: str,
                           interval: Optional[str] = None) -> List[Dict[str, Any]]:
        """
        Get historical OHLC data from DhanHQ API.

        Args:
            symbol: Symbol name (NIFTY, BANKNIFTY, etc.)
            from_date: Start date in 'YYYY-MM-DD' format
            to_date: End date in 'YYYY-MM-DD' format, inclusive
            interval: For intraday data - '1', '5', '15', '25', '60' (minutes)
                     None for daily data

        Returns:
            List of OHLC data dictionaries

        Raises:
            DhanHQError: For API errors or invalid parameters
        """
        security_info = self.get_security_id(symbol)
        if not security_info:
            raise DhanHQError(f"Security ID not found for symbol: {symbol}")

        security_id, segment, instrument = security_info

        # Choose endpoint based on data type
        if interval is None:
            # Daily historical data
            endpoint = "/charts/historical"
            data = {
                "securityId": security_id,
                "exchangeSegment": segment,
                "instrument": instrument,
                "expiryCode": 0,
                "oi": False,
                "fromDate": from_date,
                # Dhan's daily toDate is non-inclusive; ours is inclusive
                "toDate": (date.fromisoformat(to_date) + timedelta(days=1)).isoformat()
            }
        else:
            # Intraday historical data
            endpoint = "/charts/intraday"
            data = {
                "securityId": security_id,
                "exchangeSegment": segment,
                "instrument": instrument,
                "interval": interval,
                "oi": False,
                "fromDate": f"{from_date} 09:15:00",
                "toDate": f"{to_date} 15:30:00"
            }

        try:
            response = self._make_request(endpoint, data)

            if not response:
                logger.warning(f"No response returned for {symbol}")
                return []

            # DhanHQ returns arrays for each field directly
            ohlc_data = []
            if all(key in response for key in ['open', 'high', 'low', 'close', 'volume', 'timestamp']):
                for i in range(len(response['timestamp'])):
                    ohlc_data.append({
                        'timestamp': response['timestamp'][i],
                        'open': float(response['open'][i]),
                        'high': float(response['high'][i]),
                        'low': float(response['low'][i]),
                        'close': float(response['close'][i]),
                        'volume': int(response['volume'][i])
                    })

                logger.debug(f"Retrieved {len(ohlc_data)} {interval or 'daily'} candles for {symbol}")

            return ohlc_data

        except DhanHQError:
            raise
        except Exception as e:
            raise DhanHQError(f"Failed to get historical data for {symbol}: {str(e)}") from e

    def get_rolling_option(self, symbol: str, expiry_flag: str, expiry_code: int, offset: int, option_type: str,
                           day: str) -> List[Dict[str, Any]]:
        """
        Get one day of past 1-minute option candles at a distance from the money.

        Dhan has no past candles by contract: it sends whichever strike was that far from the
        money in each minute, and says which one it was.

        Args:
            symbol: Index name
            expiry_flag: 'WEEK' or 'MONTH'
            expiry_code: 1 for the nearest expiry on that day, 2 for the next, 3 for the one after
            offset: Strikes above (positive) or below (negative) the at-the-money strike
            option_type: 'CE' or 'PE'
            day: Date in 'YYYY-MM-DD' format

        Returns:
            One dictionary per minute with timestamp, open, high, low, close, volume, oi, strike and
            spot; empty when Dhan has nothing

        Raises:
            DhanHQError: For API errors or a response in another shape
        """
        security_info = self.get_security_id(symbol)
        if not security_info:
            raise DhanHQError(f"Symbol {symbol} not supported")

        fields = ("open", "high", "low", "close", "volume", "oi", "strike", "spot")
        response = self._make_request("/charts/rollingoption", {
            "securityId": security_info[0],
            "exchangeSegment": f"{instrument_master.lookup(symbol).exchange}_FNO",
            "instrument": "OPTIDX",
            "interval": "1",
            "expiryFlag": expiry_flag,
            "expiryCode": str(expiry_code),
            "strike": f"ATM{offset:+d}" if offset else "ATM",
            "drvOptionType": {"CE": "CALL", "PE": "PUT"}[option_type],
            "requiredData": list(fields),
            "fromDate": day,
            "toDate": day,
        })
        try:
            side = response["data"].get(option_type.lower())
            if not side or not side["timestamp"]:
                return []
            columns = [side[name] for name in ("timestamp", *fields)]
            return [dict(zip(("timestamp", *fields), row, strict=True)) for row in zip(*columns, strict=True)]
        except (AttributeError, KeyError, TypeError, ValueError) as e:
            raise DhanHQError(f"Unexpected past option data for {symbol} ({type(e).__name__})") from e



# Global client instance
dhanhq_client = DhanHQClient()
