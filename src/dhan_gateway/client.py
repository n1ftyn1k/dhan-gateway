"""Typed Python client for a running dhan-gateway's read endpoints.

    from dhan_gateway.client import GatewayClient

    with GatewayClient() as gateway:  # DHAN_GATEWAY_URL, DHAN_GATEWAY_API_KEY
        chain = gateway.option_chain("NIFTY")

Works on the core install (`pip install dhan-gateway`): this module imports
nothing from the server side of the package. Every method is one authenticated
GET and returns the `data` object of the gateway's response.
"""

import os
import warnings
from datetime import date, datetime
from typing import Any, NotRequired, TypedDict
from urllib.parse import quote, urlsplit

import requests

__all__ = [
    "AuthenticationError",
    "BadRequestError",
    "Candle",
    "ConfigurationError",
    "ExpiryDates",
    "GatewayClient",
    "GatewayError",
    "GatewayUnavailableError",
    "MarketDay",
    "MarketHoliday",
    "MarketHolidays",
    "MarketHours",
    "MarketStatus",
    "NoTokenError",
    "NotFoundError",
    "Ohlc",
    "OptionChain",
    "OptionQuote",
    "RateLimitedError",
    "SpecialSession",
    "StrikeByDelta",
    "StrikeDetails",
    "StrikeRow",
    "SymbolInfo",
    "SymbolSearch",
    "TokenStatus",
    "UnderlyingPrice",
]

DEFAULT_URL = "http://127.0.0.1:5003"
URL_ENV = "DHAN_GATEWAY_URL"
API_KEY_ENV = "DHAN_GATEWAY_API_KEY"

DateLike = date | str


class GatewayError(Exception):
    """Base class for every error raised by GatewayClient.

    Attributes:
        status_code: HTTP status of the gateway's response, or None when there was none.
    """

    def __init__(self, message: str, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


class ConfigurationError(GatewayError, ValueError):
    """The client was created without an API key."""


class AuthenticationError(GatewayError):
    """401: the gateway rejected the API key."""


class BadRequestError(GatewayError):
    """400: the gateway rejected a parameter (bad date, delta, interval, ...).

    Gateway 0.1.0 and older also answer 400 for an unknown symbol; newer ones answer 404.
    """


class NotFoundError(GatewayError):
    """404: no matching strike or expiry, a route this gateway version lacks, or an unknown symbol.

    An unknown symbol is a 400 (gateway <= 0.1.0) or a 404 (newer).
    """


class RateLimitedError(GatewayError):
    """429: Dhan's daily data cap is used up.

    Attributes:
        retry_after: seconds to wait, from the Retry-After header; None if absent or not a number.
    """

    def __init__(self, message: str, status_code: int | None = 429, retry_after: int | None = None):
        super().__init__(message, status_code)
        self.retry_after = retry_after


class GatewayUnavailableError(GatewayError):
    """The gateway could not answer: 5xx, a redirect, a non-JSON body, or no connection."""


class NoTokenError(GatewayUnavailableError):
    """503: the gateway has no valid Dhan access token."""


class OptionQuote(TypedDict):
    delta: float
    gamma: float
    theta: float
    vega: float
    lastPrice: float
    averagePrice: float
    impliedVolatility: float
    openInterest: int
    previousOpenInterest: int
    previousVolume: int
    volume: int
    securityId: int | str | None
    topBidPrice: float
    topBidQuantity: int
    topAskPrice: float
    topAskQuantity: int


class StrikeRow(TypedDict):
    strikePrice: float
    ce: OptionQuote
    pe: OptionQuote


class OptionChain(TypedDict):
    underlying_price: float
    option_chain: list[StrikeRow]
    symbol: str
    expiry: str
    timestamp: str


class StrikeDetails(TypedDict):
    strike_price: float
    actual_delta: float
    gamma: float
    theta: float
    vega: float
    last_price: float
    implied_volatility: float
    open_interest: int
    volume: int


class StrikeByDelta(TypedDict):
    symbol: str
    expiry: str
    target_delta: float
    option_type: str
    strike_price: float
    underlying_price: float | None
    details: StrikeDetails


class ExpiryDates(TypedDict):
    symbol: str
    expiry_dates: list[str]


class UnderlyingPrice(TypedDict):
    symbol: str
    price: float


class Candle(TypedDict):
    timestamp: int
    open: float
    high: float
    low: float
    close: float
    volume: int


class Ohlc(TypedDict):
    symbol: str
    interval: str
    from_date: str
    to_date: str
    count: int
    data: list[Candle]


class PastCandle(Candle):
    """The volatility (in percent) and the Greeks are null where the price has no valid volatility."""
    open_interest: int
    spot: float
    implied_volatility: float | None
    delta: float | None
    gamma: float | None
    theta: float | None
    vega: float | None


# Not a class: `from` is a keyword
PastGap = TypedDict("PastGap", {"from": str, "to": str, "reason": str})


class PastOption(TypedDict):
    symbol: str
    expiry: str
    strike: int
    option_type: str
    interval: str
    from_date: str
    to_date: str
    count: int
    data: list[PastCandle]
    gaps: list[PastGap]


class TokenStatus(TypedDict):
    has_token: bool
    is_valid: bool
    expires_at: str | None
    minutes_until_expiry: int | None
    requires_refresh: bool
    auth_method: NotRequired[str]
    client_id: NotRequired[str]
    last_renewed_at: str | None
    renewal_count: int
    last_renewal_result: str | None
    oauth_configured: bool
    recommendations: list[str]


class SymbolInfo(TypedDict):
    symbol: str
    name: str
    type: str
    exchange: str
    security_id: str
    segment: str
    instrument: str
    has_options: bool


class SymbolSearch(TypedDict):
    symbols: list[SymbolInfo]
    count: int
    source: str
    as_of: str | None


class MarketHours(TypedDict):
    """Continuous trading, HH:MM in IST. Both null when closed, or when the hours are not announced yet."""
    open: str | None
    close: str | None


class MarketDay(TypedDict):
    date: str
    is_trading_day: bool
    description: str | None
    equity: MarketHours
    derivatives: MarketHours
    previous_trading_day: str | None
    next_trading_day: str | None


class MarketStatus(MarketDay):
    """`equity_open` and `derivatives_open` are null when the day's hours are not announced yet."""
    as_of: str
    equity_open: bool | None
    derivatives_open: bool | None


class MarketHoliday(TypedDict):
    date: str
    description: str


class SpecialSession(TypedDict):
    date: str
    description: str
    equity: MarketHours
    derivatives: MarketHours


class MarketHolidays(TypedDict):
    year: int
    holidays: list[MarketHoliday]
    special_sessions: list[SpecialSession]


def _segment(value: Any) -> str:
    """One URL path segment; dates become YYYY-MM-DD and reserved characters are escaped (M&M, INDIA VIX)."""
    text = _text(value)
    # "." and ".." survive quoting and would be resolved by the server into a different route
    if text in ("", ".", ".."):
        raise ValueError(f"Invalid path value: {text!r}")
    return quote(text, safe="")


def _text(value: Any) -> str:
    if isinstance(value, datetime):
        value = value.date()
    return value.isoformat() if isinstance(value, date) else str(value)


def _retry_after(response: requests.Response) -> int | None:
    try:
        seconds = int(response.headers.get("Retry-After", ""))
    except ValueError:
        return None
    return seconds if seconds >= 0 else None


class GatewayClient:
    """Client for the read endpoints of a running dhan-gateway.

    Args:
        base_url: Gateway base URL. Default: $DHAN_GATEWAY_URL, else http://127.0.0.1:5003.
        api_key: The gateway's GATEWAY_API_KEY. Default: $DHAN_GATEWAY_API_KEY.
        timeout: Seconds to wait for each response. An uncached request can queue behind
            the gateway's upstream rate limiter, so keep it well above its RATE_LIMIT_* settings.
        session: A requests.Session to use. The client closes only a session it created.

    Raises:
        ConfigurationError: no API key was given or found in the environment.

    Dates are `datetime.date` or 'YYYY-MM-DD' strings; both ends of a range are inclusive.
    A gateway in demo mode (`dhan-gateway --demo`) serves made-up data: the client then warns once.
    Every method raises a GatewayError subclass on failure, and ValueError for a symbol,
    date or other path value that is empty, "." or "..".
    """

    def __init__(self, base_url: str | None = None, api_key: str | None = None, timeout: float = 30.0,
                 session: requests.Session | None = None):
        self.base_url = (base_url or os.environ.get(URL_ENV) or DEFAULT_URL).rstrip("/")
        self._api_key = api_key or os.environ.get(API_KEY_ENV) or ""
        if not self._api_key:
            raise ConfigurationError(f"No gateway API key: pass api_key or set {API_KEY_ENV} (the gateway's "
                                     "GATEWAY_API_KEY)")
        # For repr and error messages: without any user:password@ part
        parts = urlsplit(self.base_url)
        self._display_url = parts._replace(netloc=parts.netloc.rpartition("@")[2]).geturl()
        self.timeout = timeout
        self._owns_session = session is None
        self._session = session or requests.Session()
        self._demo_warned = False

    def __enter__(self) -> "GatewayClient":
        return self

    def __exit__(self, *exc_info: Any) -> None:
        self.close()

    def __repr__(self) -> str:
        return f"GatewayClient(base_url={self._display_url!r})"

    def close(self) -> None:
        if self._owns_session:
            self._session.close()

    def option_chain(self, symbol: str, expiry: DateLike | None = None) -> OptionChain:
        """Option chain with greeks for an expiry (default: the nearest one)."""
        if expiry is None:
            return self._get("api/v1/option-chain", symbol)
        return self._get("api/v1/option-chain", symbol, expiry)

    def strike_by_delta(self, symbol: str, expiry: DateLike, target_delta: float | str,
                        option_type: str) -> StrikeByDelta:
        """Strike whose delta is closest to `target_delta`.

        Args:
            target_delta: A decimal, 0 < |delta| <= 1: 0.3 means "30 delta". The sign is ignored.
            option_type: 'CE' or 'PE'.
        """
        return self._get("api/v1/strike-by-delta", symbol, expiry, target_delta, option_type)

    def expiry_dates(self, symbol: str) -> ExpiryDates:
        """Available expiries, nearest first."""
        return self._get("api/v1/expiry-dates", symbol)

    def underlying_price(self, symbol: str) -> UnderlyingPrice:
        """Spot price of the underlying, read from the gateway's cached option chain."""
        return self._get("api/v1/underlying-price", symbol)

    def ohlc_daily(self, symbol: str, from_date: DateLike | None = None, to_date: DateLike | None = None) -> Ohlc:
        """Daily candles. Gateway defaults: the last 30 days, up to today."""
        return self._get("api/v1/ohlc/daily", symbol, params={"from_date": from_date, "to_date": to_date})

    def ohlc_intraday(self, symbol: str, interval: int | str, from_date: DateLike | None = None,
                      to_date: DateLike | None = None) -> Ohlc:
        """Intraday candles; at most 90 days per request. Gateway defaults: today only.

        Args:
            interval: Candle size in minutes: 1, 5, 15, 25 or 60.
        """
        return self._get("api/v1/ohlc/intraday", symbol,
                         params={"interval": interval, "from_date": from_date, "to_date": to_date})

    def ohlc_historical(self, symbol: str, from_date: DateLike, to_date: DateLike,
                        interval: int | str | None = None) -> Ohlc:
        """Candles between two dates.

        Args:
            interval: 'daily' (the gateway's default) or minutes: 1, 5, 15, 25 or 60.
        """
        return self._get("api/v1/ohlc/historical", symbol, from_date, to_date, params={"interval": interval})

    def past_option(self, symbol: str, expiry: DateLike, strike: int, option_type: str,
                    from_date: DateLike | None = None, to_date: DateLike | None = None,
                    interval: int | str | None = None) -> PastOption:
        """Past candles with Greeks for one NIFTY, BANKNIFTY, FINNIFTY or SENSEX contract, since 2022.

        Check `gaps`: Dhan has data only near the market. Needs a gateway of 0.6.0 or newer; older ones
        raise NotFoundError. An uncached fortnight takes the gateway 10 to 45 seconds, and longer while it
        is busy, so this waits at least 180 seconds whatever the client's timeout. The gateway runs two
        such requests at a time and answers more with RateLimitedError.

        Args:
            option_type: 'CE' or 'PE'.
            from_date: Default: the same day as `to_date`. At most 14 days per request.
            to_date: Default: the contract's last finished trading day.
            interval: Candle size in minutes: 1, 5 (the gateway's default), 15 or 60.
        """
        return self._get("api/v1/past-option", symbol, expiry, strike, option_type,
                         params={"from_date": from_date, "to_date": to_date, "interval": interval},
                         timeout=max(self.timeout, 180))

    def token_status(self) -> TokenStatus:
        """State of the gateway's Dhan token. Never contains the token itself."""
        return self._get("api/v1/auth/status")

    def symbols(self, q: str | None = None, type: str | None = None, limit: int | None = None) -> SymbolSearch:
        """Search the symbols the other methods accept.

        Needs a gateway with the instrument master (0.2.0 and newer); older gateways
        have no such route and this raises NotFoundError.

        Args:
            q: Prefix of the symbol or name.
            type: 'index' or 'stock'.
            limit: 1 to 50 (the gateway's default is 50).
        """
        return self._get("api/v1/symbols", params={"q": q, "type": type, "limit": limit})

    def market_status(self) -> MarketStatus:
        """Whether NSE/BSE equity and equity derivatives are open now, with today's hours.

        The three market methods need a gateway newer than 0.3.0; older ones raise NotFoundError.
        """
        return self._get("api/v1/market/status")

    def market_day(self, day: DateLike) -> MarketDay:
        """Whether the market trades on a date, its hours, and the trading days before and after it."""
        return self._get("api/v1/market/day", day)

    def market_holidays(self, year: int | None = None) -> MarketHolidays:
        """Weekday holidays and special sessions of a year (default: the current one)."""
        return self._get("api/v1/market/holidays", params={"year": year})

    def health(self) -> dict[str, Any]:
        """The gateway's /health report, also when it says "unhealthy" (HTTP 503): check `status`."""
        return self._get("health", enveloped=False)

    def _get(self, prefix: str, *segments: Any, params: dict[str, Any] | None = None, enveloped: bool = True,
             timeout: float | None = None) -> Any:
        path = "/".join([prefix, *(_segment(s) for s in segments)])
        query = {name: _text(value) for name, value in (params or {}).items() if value is not None}
        try:
            response = self._session.get(
                f"{self.base_url}/{path}",
                params=query,
                headers={"X-API-Key": self._api_key, "Accept": "application/json"},
                timeout=timeout or self.timeout,
                allow_redirects=False,
            )
        except requests.RequestException as e:
            # Only the exception type: its text can carry the URL, and nothing here should echo request detail
            raise GatewayUnavailableError(
                self._safe(f"Cannot reach dhan-gateway at {self._display_url} ({type(e).__name__})")
            ) from None

        status = response.status_code
        try:
            body = response.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            body = {}

        if body.get("demo") and not self._demo_warned:
            self._demo_warned = True
            warnings.warn("This dhan-gateway runs in demo mode: the data is made up, not market data", stacklevel=3)

        if not enveloped and "status" in body and status in (200, 503):
            return body
        if status == 200 and enveloped and body.get("success") is True and "data" in body:
            return body["data"]
        raise self._error(response, body, path)

    def _error(self, response: requests.Response, body: dict[str, Any], path: str) -> GatewayError:
        status = response.status_code
        detail = body.get("error")
        detail = detail if isinstance(detail, str) and detail else "unexpected response"
        message = self._safe(f"dhan-gateway returned {status} for /{path}: {detail}")

        if status == 401:
            return AuthenticationError(self._safe(f"dhan-gateway rejected the API key (401). Check {API_KEY_ENV}."),
                                       status)
        if status == 400:
            return BadRequestError(message, status)
        if status == 404:
            return NotFoundError(message, status)
        if status == 429:
            return RateLimitedError(message, status, retry_after=_retry_after(response))
        if status == 503 and "token" in detail.lower():
            return NoTokenError(message, status)
        if status >= 500 or 300 <= status < 400 or status == 200:
            return GatewayUnavailableError(message, status)
        return GatewayError(message, status)

    def _safe(self, message: str) -> str:
        return message.replace(self._api_key, "***")
