"""`dhan-gateway-mcp`: Model Context Protocol server for a running dhan-gateway.

A thin client: every tool is one authenticated GET against the gateway's HTTP
API, so MCP traffic shares the gateway's token, cache and rate limiter. It
never touches the token store and exposes read-only tools only.

    DHAN_GATEWAY_URL       gateway base URL (default http://127.0.0.1:5003)
    DHAN_GATEWAY_API_KEY   the gateway's GATEWAY_API_KEY (required)
    DHAN_GATEWAY_TIMEOUT   seconds to wait for the gateway (default 30)
"""

import argparse
import os
import sys
from datetime import date
from typing import Annotated, Any, Literal

import requests
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from dhan_gateway import __version__

DEFAULT_URL = 'http://127.0.0.1:5003'
# An option-chain cache miss can queue behind the gateway's ~3 s upstream rate limiter
DEFAULT_TIMEOUT = 30.0

# The pattern keeps path separators out of the request URL
Symbol = Annotated[str, Field(
    pattern=r'^[A-Za-z0-9]+$',
    description=(
        "Underlying symbol, case-insensitive: any index or F&O stock in Dhan's instrument master, e.g. NIFTY, "
        "BANKNIFTY, FINNIFTY, MIDCPNIFTY, SENSEX, BANKEX, RELIANCE, HDFCBANK. Letters and digits only: leave "
        "out spaces and hyphens (BAJAJAUTO, INDIAVIX). The gateway's /api/v1/symbols endpoint lists them all."
    ),
)]
IntradayInterval = Literal['1', '5', '15', '25', '60']

READ_ONLY = ToolAnnotations(read_only_hint=True)

mcp = MCPServer(
    'dhan-gateway',
    version=__version__,
    instructions=(
        "Read-only Indian index and stock market data from the DhanHQ broker API, served through a self-hosted "
        "dhan-gateway: option chains with greeks, expiry dates, spot prices, OHLC candles and the NSE/BSE market "
        "calendar. Symbols are any index "
        "(NIFTY, BANKNIFTY, FINNIFTY, MIDCPNIFTY, SENSEX, BANKEX, ...) or F&O stock (RELIANCE, HDFCBANK, ...) "
        "in Dhan's instrument master. An unknown symbol returns an error with suggestions. "
        "Dates are YYYY-MM-DD and date ranges include both ends. Data is "
        "cached by the gateway (option chains for about a minute) and is not tick-by-tick. "
        "No tool places orders or changes anything."
    ),
)


DEMO_NOTE = "Demo mode: made-up data from a gateway without a Dhan account. Tell the user."


def settings() -> tuple[str, str, float]:
    """Read the configuration from the environment.

    Returns:
        (gateway base URL, gateway API key, timeout in seconds)

    Raises:
        ValueError: If the API key is missing or the timeout is not a positive number.
    """
    api_key = os.environ.get('DHAN_GATEWAY_API_KEY', '').strip()
    if not api_key:
        raise ValueError("DHAN_GATEWAY_API_KEY is not set (use the gateway's GATEWAY_API_KEY)")
    try:
        timeout = float(os.environ.get('DHAN_GATEWAY_TIMEOUT') or DEFAULT_TIMEOUT)
    except ValueError:
        timeout = 0
    if not timeout > 0:
        raise ValueError("DHAN_GATEWAY_TIMEOUT must be a positive number of seconds")
    return (os.environ.get('DHAN_GATEWAY_URL') or DEFAULT_URL).rstrip('/'), api_key, timeout


def _get(path: str, params: dict[str, Any] | None = None, at_least: float = 0) -> dict[str, Any]:
    """GET a gateway API path and return the `data` of its JSON envelope.

    Args:
        at_least: Seconds to wait even if the configured timeout is shorter.

    Raises:
        ToolError: With a message that is safe to show to the model: it never
            contains the API key or the request URL.
    """
    try:
        url, api_key, timeout = settings()
    except ValueError as e:
        raise ToolError(str(e)) from None

    try:
        # Never follow a redirect: it would carry the API key to wherever it points
        response = requests.get(f"{url}/api/v1{path}", params=params, headers={'X-API-Key': api_key},
                                timeout=max(timeout, at_least), allow_redirects=False)
    except requests.RequestException as e:
        # str(e) carries the request URL
        raise ToolError(
            f"Could not reach dhan-gateway ({type(e).__name__}). "
            "Check that it is running and that DHAN_GATEWAY_URL is right."
        ) from None

    try:
        body = response.json()
    except ValueError:
        body = None
    if not isinstance(body, dict):
        body = {}
    if response.ok and body.get('success'):
        data = body.get('data')
        return {'demo': DEMO_NOTE, **data} if body.get('demo') else data

    status = response.status_code
    if 300 <= status < 400:
        raise ToolError(
            f"dhan-gateway answered with a redirect ({status}). DHAN_GATEWAY_URL is probably wrong, "
            "or it points at a proxy that wants its own login."
        )
    if status == 401:
        raise ToolError("dhan-gateway rejected the API key (401). Check DHAN_GATEWAY_API_KEY.")
    error = body.get('error')
    if status == 503 and 'token' in str(error).lower():
        raise ToolError(
            "dhan-gateway has no valid DhanHQ access token (503). Renew it on the gateway "
            "(`dhan-token renew` or its /auth/manual page), then retry."
        )
    if status == 503:
        raise ToolError("dhan-gateway is unavailable (503). Retry shortly.")
    raise ToolError(f"dhan-gateway returned an error ({status}): {error or 'unexpected response'}")


def _date_params(from_date: date | None, to_date: date | None) -> dict[str, str]:
    dates = {'from_date': from_date, 'to_date': to_date}
    return {name: value.isoformat() for name, value in dates.items() if value}


@mcp.tool(annotations=READ_ONLY)
def get_option_chain(
    symbol: Symbol,
    expiry: Annotated[date | None, Field(description="Expiry date, YYYY-MM-DD. Omit for the nearest expiry.")] = None,
    strikes_around_atm: Annotated[int | None, Field(
        ge=1, description="Keep only this many strikes on each side of the at-the-money strike. Omit for all.",
    )] = None,
) -> dict[str, Any]:
    """Get the option chain with greeks for an index and expiry.

    Returns `underlying_price` and `option_chain`: one row per strike, sorted by `strikePrice`, each with
    `ce` (call) and `pe` (put) legs carrying delta, gamma, theta, vega, lastPrice, impliedVolatility,
    openInterest, volume and top bid/ask. Put deltas are negative. Illiquid strikes report zeros.

    A full chain has a hundred or more strikes. Pass `strikes_around_atm` (10 is a good start) unless you
    need every strike: the chain is then cut to the strike nearest the underlying price plus that many
    strikes on each side. If the gateway reports no underlying price there is no at-the-money strike to
    centre on: the full chain is returned with a `note` saying so. Use get_expiry_dates to list valid
    expiries.
    """
    data = _get(f"/option-chain/{symbol}/{expiry.isoformat()}" if expiry else f"/option-chain/{symbol}")
    chain, price = data.get('option_chain'), data.get('underlying_price')
    if strikes_around_atm and chain:
        if price:
            atm = min(range(len(chain)), key=lambda i: abs(chain[i]['strikePrice'] - price))
            data['option_chain'] = chain[max(atm - strikes_around_atm, 0):atm + strikes_around_atm + 1]
        else:
            data['note'] = "strikes_around_atm was not applied: no underlying price, so this is the full chain"
    return data


@mcp.tool(annotations=READ_ONLY)
def find_strike_by_delta(
    symbol: Symbol,
    expiry: Annotated[date, Field(description="Expiry date, YYYY-MM-DD")],
    target_delta: Annotated[float, Field(
        description="Delta as a decimal with 0 < |delta| <= 1: 0.3 means \"30 delta\" (30 is rejected)",
    )],
    option_type: Annotated[Literal['CE', 'PE'], Field(description="CE for a call, PE for a put")],
) -> dict[str, Any]:
    """Find the strike whose delta is closest to a target, for calls or puts of one expiry.

    The sign of `target_delta` is ignored, so 0.25 and -0.25 both find the "25 delta" put when
    `option_type` is PE. Returns `strike_price`, `underlying_price` and `details` (actual_delta, gamma,
    theta, vega, last_price, implied_volatility, open_interest, volume).
    """
    return _get(f"/strike-by-delta/{symbol}/{expiry.isoformat()}/{target_delta}/{option_type}")


@mcp.tool(annotations=READ_ONLY)
def get_expiry_dates(symbol: Symbol) -> dict[str, Any]:
    """List the available option expiry dates (YYYY-MM-DD) for an index, in the order Dhan sends them."""
    return _get(f"/expiry-dates/{symbol}")


@mcp.tool(annotations=READ_ONLY)
def get_underlying_price(symbol: Symbol) -> dict[str, Any]:
    """Get the spot price of an index.

    The price is read from the gateway's cached option chain, so it can be about a minute old.
    """
    return _get(f"/underlying-price/{symbol}")


@mcp.tool(annotations=READ_ONLY)
def get_ohlc_daily(
    symbol: Symbol,
    from_date: Annotated[date | None, Field(description="First day, YYYY-MM-DD. Default: 30 days ago.")] = None,
    to_date: Annotated[date | None, Field(description="Last day, YYYY-MM-DD, inclusive. Default: today.")] = None,
) -> dict[str, Any]:
    """Get daily OHLC candles for an index. Both dates are inclusive; the default is the last 30 days.

    Returns `count` and `data`: a list of candles, each with `timestamp` (Unix epoch seconds as sent by
    Dhan; convert it in Asia/Kolkata), `open`, `high`, `low`, `close` and `volume`.
    """
    return _get(f"/ohlc/daily/{symbol}", _date_params(from_date, to_date))


@mcp.tool(annotations=READ_ONLY)
def get_ohlc_intraday(
    symbol: Symbol,
    interval: Annotated[IntradayInterval, Field(description="Candle size in minutes, as a string")],
    from_date: Annotated[date | None, Field(description="First day, YYYY-MM-DD. Default: same as to_date.")] = None,
    to_date: Annotated[date | None, Field(description="Last day, YYYY-MM-DD, inclusive. Default: today.")] = None,
) -> dict[str, Any]:
    """Get intraday OHLC candles for an index. Both dates are inclusive; the default is today only.

    `to_date` may be at most 90 days after `from_date` (91 days inclusive). One-minute candles over many
    days are large: prefer a wider interval or a short range.

    Returns `count` and `data`: a list of candles, each with `timestamp` (Unix epoch seconds as sent by
    Dhan; convert it in Asia/Kolkata), `open`, `high`, `low`, `close` and `volume`.
    """
    return _get(f"/ohlc/intraday/{symbol}", {'interval': interval, **_date_params(from_date, to_date)})


@mcp.tool(annotations=READ_ONLY)
def get_ohlc_historical(
    symbol: Symbol,
    from_date: Annotated[date, Field(description="First day, YYYY-MM-DD")],
    to_date: Annotated[date, Field(description="Last day, YYYY-MM-DD, inclusive")],
    interval: Annotated[Literal['daily'] | IntradayInterval, Field(
        description="'daily', or a candle size in minutes as a string",
    )] = 'daily',
) -> dict[str, Any]:
    """Get OHLC candles for an index between two dates, both inclusive.

    Daily candles by default. With an intraday `interval`, `to_date` may be at most 90 days after
    `from_date` (91 days inclusive).

    Returns `count` and `data`: a list of candles, each with `timestamp` (Unix epoch seconds as sent by
    Dhan; convert it in Asia/Kolkata), `open`, `high`, `low`, `close` and `volume`.
    """
    return _get(f"/ohlc/historical/{symbol}/{from_date.isoformat()}/{to_date.isoformat()}", {'interval': interval})


@mcp.tool(annotations=READ_ONLY)
def get_past_option(
    symbol: Annotated[Literal['NIFTY', 'BANKNIFTY', 'FINNIFTY', 'SENSEX'], Field(description="Index")],
    expiry: Annotated[date, Field(description="Expiry date of the contract, YYYY-MM-DD, past or coming")],
    strike: Annotated[int, Field(description="Strike price")],
    option_type: Annotated[Literal['CE', 'PE'], Field(description="CE for a call, PE for a put")],
    from_date: Annotated[date | None, Field(description="First day, YYYY-MM-DD. Default: same as to_date.")] = None,
    to_date: Annotated[date | None, Field(
        description="Last day, YYYY-MM-DD, inclusive. Default: the contract's last finished trading day.",
    )] = None,
    interval: Annotated[Literal['1', '5', '15', '60'], Field(
        description="Candle size in minutes, as a string",
    )] = '15',
) -> dict[str, Any]:
    """Get past candles with greeks for one index option contract, since 2022.

    At most 14 days per request, finished days only. If `expiry` is not an expiry date, the error names
    the nearest ones.

    Returns `count` and `data`: a list of candles, each with `timestamp` (Unix epoch seconds; convert it
    in Asia/Kolkata), `open`, `high`, `low`, `close`, `volume`, `open_interest`, `spot` (the index),
    `implied_volatility` in percent, `delta`, `gamma`, `theta` and `vega`. The last five are null where
    the price has no valid volatility.

    A gateway older than 0.6.0 answers "Endpoint not found".

    Choose the interval to keep the answer short: a day has some 26 candles of 15 minutes, or 390 of one.

    Dhan has data only near the market: 10 strikes each side for the nearest weekly and the nearest monthly
    expiry, 3 for later ones (10 until 25 November 2025).
    FINNIFTY and SENSEX contracts are covered only while they are the nearest expiry. `gaps` lists every
    period without data or trades and why. Mention gaps that matter for the question; never fill them in.
    """
    return _get(f"/past-option/{symbol}/{expiry.isoformat()}/{strike}/{option_type}",
                {'interval': interval, **_date_params(from_date, to_date)}, at_least=180)


@mcp.tool(annotations=READ_ONLY)
def get_market_status(
    day: Annotated[date | None, Field(description="A date, YYYY-MM-DD. Omit for the status right now.")] = None,
) -> dict[str, Any]:
    """Check whether NSE/BSE is open now, or whether it trades on a given date.

    Covers equity and equity derivatives (F&O). Returns `is_trading_day`, `description` (the holiday or
    special session, if any), the `equity` and `derivatives` hours in IST, `previous_trading_day` and
    `next_trading_day`. Without `day` it also returns `as_of`, `equity_open` and `derivatives_open`.

    Since 7 December 2026, index contracts stop trading at 15:30 on their expiry day, before the
    `derivatives` close. Null hours on a trading day mean the exchanges have not announced them yet;
    a null previous or next trading day is outside the calendar's years.
    """
    return _get(f"/market/day/{day.isoformat()}" if day else "/market/status")


@mcp.tool(annotations=READ_ONLY)
def get_market_holidays(
    year: Annotated[int | None, Field(description="Calendar year. Omit for the current one.")] = None,
) -> dict[str, Any]:
    """List the NSE/BSE weekday holidays and special sessions (such as Muhurat trading) of a year."""
    return _get("/market/holidays", {'year': year} if year is not None else None)


@mcp.tool(annotations=READ_ONLY)
def get_token_status() -> dict[str, Any]:
    """Check whether the gateway holds a valid DhanHQ access token.

    Returns has_token, is_valid, expires_at, minutes_until_expiry and renewal history. The token itself
    and the Dhan client ID are never returned. Call this first when other tools fail with a "no valid
    DhanHQ access token" error.
    """
    status = _get("/auth/status")
    status.pop('client_id', None)
    # The gateway's advice names its write endpoints, which no tool here can call
    if 'recommendations' in status:
        status['recommendations'] = [tip for tip in status['recommendations'] if '/auth/' not in tip]
    return status


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog='dhan-gateway-mcp', description=__doc__.split('\n')[0])
    parser.add_argument('--transport', choices=('stdio', 'streamable-http'), default='stdio',
                        help='stdio (default), or streamable-http to serve MCP over HTTP at /mcp')
    parser.add_argument('--host', default='127.0.0.1',
                        help='streamable-http bind address (default 127.0.0.1; the endpoint has no authentication)')
    parser.add_argument('--port', type=int, default=8000, help='streamable-http port (default 8000)')
    args = parser.parse_args(argv)

    try:
        settings()
    except ValueError as e:
        print(f"dhan-gateway-mcp: {e}", file=sys.stderr)
        return 2

    if args.transport == 'stdio':
        mcp.run()
    else:
        mcp.run(transport=args.transport, host=args.host, port=args.port)
    return 0


if __name__ == '__main__':
    sys.exit(main())
