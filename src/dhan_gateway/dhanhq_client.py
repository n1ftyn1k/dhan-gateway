"""
DhanHQ Client wrapper for dhan-gateway.

Provides a clean interface to DhanHQ broker API with automatic token management,
rate limiting, retries, and error handling.
"""

import logging
import threading
import time
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

import requests

from dhan_gateway.config import get_config
from dhan_gateway.database import log_api_request
from dhan_gateway.token_manager import token_manager

# Setup logging
logger = logging.getLogger(__name__)

# Configuration
config = get_config()


class DhanHQError(Exception):
    """Custom exception for DhanHQ API errors."""
    pass


class DhanHQClient:
    """
    DhanHQ API client with automatic token management and rate limiting.

    Handles authentication, rate limiting, and error handling for DhanHQ API calls.
    Rate limit: 1 request per 3 seconds as per API documentation.
    """

    def __init__(self):
        self.base_url = config.DHANHQ_BASE_URL
        self.client_id = config.DHANHQ_CLIENT_ID
        self.last_request_time = 0
        self.min_request_interval = config.RATE_LIMIT_SECONDS
        self._rate_limit_lock = threading.Lock()

        # Security ID mappings for major indices
        self.security_mappings = {
            "NIFTY": {"security_id": "13", "segment": "IDX_I", "instrument": "INDEX"},
            "BANKNIFTY": {"security_id": "25", "segment": "IDX_I", "instrument": "INDEX"},
            "SENSEX": {"security_id": "51", "segment": "IDX_I", "instrument": "INDEX"},
            "FINNIFTY": {"security_id": "27", "segment": "IDX_I", "instrument": "INDEX"}
        }

    def _wait_for_rate_limit(self):
        """Ensure rate limiting compliance (serialised across request threads)."""
        with self._rate_limit_lock:
            current_time = time.time()
            time_since_last_request = current_time - self.last_request_time

            if time_since_last_request < self.min_request_interval:
                wait_time = self.min_request_interval - time_since_last_request
                logger.debug(f"Rate limiting: waiting {wait_time:.2f} seconds")
                time.sleep(wait_time)

            self.last_request_time = time.time()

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
            raise DhanHQError("No valid access token available")

        self._wait_for_rate_limit()

        url = f"{self.base_url}{endpoint}"
        headers = {
            'access-token': access_token,
            'client-id': self.client_id,
            'Content-Type': 'application/json'
        }

        for attempt in range(max_retries):
            try:
                logger.debug(f"DhanHQ API request to {endpoint} (attempt {attempt + 1}/{max_retries})")
                start_time = time.time()

                if method.upper() == "GET":
                    response = requests.get(url, headers=headers, params=data, timeout=30)
                else:
                    response = requests.post(url, json=data, headers=headers, timeout=30)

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
                    logger.error("Authentication failed: Invalid access token")
                    # Try to refresh token for next attempt
                    if attempt < max_retries - 1:
                        logger.info("Attempting to refresh token...")
                        new_token = token_manager.get_valid_token()
                        if new_token:
                            headers['access-token'] = new_token
                            continue
                    raise DhanHQError("Authentication failed: Invalid or expired token")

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
            symbol: Trading symbol (e.g., "NIFTY", "BANKNIFTY")

        Returns:
            Tuple of (security_id, segment, instrument) or None if not found
        """
        mapping = self.security_mappings.get(symbol.upper())
        if mapping:
            return mapping["security_id"], mapping["segment"], mapping["instrument"]
        return None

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
            underlying_price = option_data.get("last_price", 0)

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

                    # Extract CE data
                    ce_data = strike_data.get("ce", {})
                    ce_greeks = ce_data.get("greeks", {})

                    # Extract PE data
                    pe_data = strike_data.get("pe", {})
                    pe_greeks = pe_data.get("greeks", {})

                    # Create standardized format
                    option_entry = {
                        "strikePrice": strike_price,
                        "ce": {
                            "delta": ce_greeks.get("delta", 0),
                            "gamma": ce_greeks.get("gamma", 0),
                            "theta": ce_greeks.get("theta", 0),
                            "vega": ce_greeks.get("vega", 0),
                            "lastPrice": ce_data.get("last_price", 0),
                            "averagePrice": ce_data.get("average_price", 0),
                            "impliedVolatility": ce_data.get("implied_volatility", 0),
                            "openInterest": ce_data.get("oi", 0),
                            "previousOpenInterest": ce_data.get("previous_oi", 0),
                            "previousVolume": ce_data.get("previous_volume", 0),
                            "volume": ce_data.get("volume", 0),
                            "securityId": ce_data.get("security_id"),
                            "topBidPrice": ce_data.get("top_bid_price", 0),
                            "topBidQuantity": ce_data.get("top_bid_quantity", 0),
                            "topAskPrice": ce_data.get("top_ask_price", 0),
                            "topAskQuantity": ce_data.get("top_ask_quantity", 0)
                        },
                        "pe": {
                            "delta": pe_greeks.get("delta", 0),
                            "gamma": pe_greeks.get("gamma", 0),
                            "theta": pe_greeks.get("theta", 0),
                            "vega": pe_greeks.get("vega", 0),
                            "lastPrice": pe_data.get("last_price", 0),
                            "averagePrice": pe_data.get("average_price", 0),
                            "impliedVolatility": pe_data.get("implied_volatility", 0),
                            "openInterest": pe_data.get("oi", 0),
                            "previousOpenInterest": pe_data.get("previous_oi", 0),
                            "previousVolume": pe_data.get("previous_volume", 0),
                            "volume": pe_data.get("volume", 0),
                            "securityId": pe_data.get("security_id"),
                            "topBidPrice": pe_data.get("top_bid_price", 0),
                            "topBidQuantity": pe_data.get("top_bid_quantity", 0),
                            "topAskPrice": pe_data.get("top_ask_price", 0),
                            "topAskQuantity": pe_data.get("top_ask_quantity", 0)
                        }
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

    def find_strike_by_delta(self, symbol: str, expiry_date: str, target_delta: float,
                           option_type: str) -> Optional[float]:
        """
        Find strike price closest to target delta value.

        Args:
            symbol: Trading symbol (e.g., "NIFTY", "BANKNIFTY")
            expiry_date: Expiry date in YYYY-MM-DD format
            target_delta: Target delta value (e.g., 0.5 for 50 delta)
            option_type: "CE" for call or "PE" for put

        Returns:
            Strike price with closest delta, or None if not found

        Raises:
            DhanHQError: If API call fails
        """
        try:
            option_data = self.get_option_chain(symbol, expiry_date)
            option_chain = option_data["option_chain"]

            # For PUT options, target delta should be negative
            if option_type.upper() == "PE" and target_delta > 0:
                target_delta = -target_delta

            best_strike = None
            min_delta_diff = float('inf')

            for strike_data in option_chain:
                strike_price = strike_data.get("strikePrice")

                # Get the appropriate option data (CE or PE)
                if option_type.upper() == "CE":
                    option_info = strike_data.get("ce", {})
                else:
                    option_info = strike_data.get("pe", {})

                if not option_info:
                    continue

                # Extract delta value
                delta = option_info.get("delta")
                if delta is None:
                    continue

                # Calculate delta difference
                delta_diff = abs(float(delta) - target_delta)
                if delta_diff < min_delta_diff:
                    min_delta_diff = delta_diff
                    best_strike = strike_price

            if best_strike:
                logger.debug(f"Found strike {best_strike} for {target_delta} delta {option_type}")
                return float(best_strike)
            else:
                logger.warning(f"No strike found for {target_delta} delta {option_type}")
                return None

        except Exception as e:
            raise DhanHQError(f"Error finding strike by delta: {str(e)}") from e

    def get_historical_data(self, symbol: str, from_date: str, to_date: str,
                           interval: Optional[str] = None) -> List[Dict[str, Any]]:
        """
        Get historical OHLC data from DhanHQ API.

        Args:
            symbol: Symbol name (NIFTY, BANKNIFTY, etc.)
            from_date: Start date in 'YYYY-MM-DD' format
            to_date: End date in 'YYYY-MM-DD' format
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
                "toDate": to_date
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


# Global client instance
dhanhq_client = DhanHQClient()
