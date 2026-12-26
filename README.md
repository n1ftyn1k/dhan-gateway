# dhan-gateway

[![CI](https://github.com/n1ftyn1k/dhan-gateway/actions/workflows/ci.yml/badge.svg)](https://github.com/n1ftyn1k/dhan-gateway/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/github/license/n1ftyn1k/dhan-gateway)](LICENSE)
[![PyPI](https://img.shields.io/pypi/v/dhan-gateway)](https://pypi.org/project/dhan-gateway/)
[![Python versions](https://img.shields.io/pypi/pyversions/dhan-gateway)](https://pypi.org/project/dhan-gateway/)
[![dhan-gateway MCP server](https://glama.ai/mcp/servers/n1ftyn1k/dhan-gateway/badges/score.svg)](https://glama.ai/mcp/servers/n1ftyn1k/dhan-gateway)

**A self-hosted REST gateway for the DhanHQ v2 API, built for Indian options traders: NSE/BSE index and stock option chains with Greeks (NIFTY, BANKNIFTY, FINNIFTY, MIDCPNIFTY, SENSEX, BANKEX, RELIANCE and every other F&O stock), strike-by-delta, expiry dates and OHLC candles. One small service owns your Dhan access token, renews it every day via TOTP, and caches and rate-limits market data for all your bots, scripts and dashboards.**

> Unofficial. Not affiliated with or endorsed by Dhan / Raise Securities. Not financial advice. Use at your own risk; you are responsible for compliance with Dhan's terms and SEBI rules.


## Why

The DhanHQ API is good, but three properties make it awkward once you have more than one program talking to it:

- **Tokens expire every 24 hours.** Something has to generate a new one every day.
- **Only one token is active at a time.** Generating a token in one bot invalidates the token every other bot is using.
- **Rate limits are strict and per account.** The option chain allows 1 request every 3 seconds; data APIs 5 per second and 100,000 per day; quotes 1 per second. Two uncoordinated clients will trip them.

dhan-gateway solves this by putting one process in front of the API:

- It is the **only** thing that holds the access token. It generates a fresh one daily with Dhan's official `generateAccessToken` API (client ID + PIN + TOTP), retries on failure, catches up after downtime, and notifies you (SMTP, webhook or Telegram) if renewal fails.
- Your trading bots, n8n workflows, Google Sheets scripts and Node services call the gateway over plain HTTP with one static API key. None of them ever see a Dhan credential.
- Responses are cached (Redis, or in-process with zero setup), concurrent requests for the same uncached chain share a single upstream call, and every upstream call waits on a rate limiter for its Dhan API category (option chain, data, quote), so candles are not held back by the option-chain interval. Ten clients polling the NIFTY option chain cost one upstream request per cache period (60 s by default).

## When NOT to use it

- **You have a single Python script.** Use the official SDK ([`dhanhq`](https://github.com/dhan-oss/DhanHQ-py)) directly. A gateway is one more thing to run.
- **You need order placement, positions, funds or live websocket feeds through the gateway.** v0.1 exposes option chain, expiries and OHLC only. See the [roadmap](docs/ROADMAP.md). You can still use the gateway purely as a token keeper (`dhan-token get`) and call those APIs yourself.
- **You need sub-second data.** The gateway deliberately trades freshness for staying inside rate limits.
- **You can't keep a service private.** It holds broker credentials. If you cannot run it on a machine you control, behind a firewall or an authenticating reverse proxy, don't run it.

## Try it without a Dhan account

Demo mode (0.5.0 and newer) runs the real gateway on made-up prices. No Dhan account, no `.env`, nothing is sent to Dhan:

```bash
docker run --rm -p 127.0.0.1:5003:5003 ghcr.io/n1ftyn1k/dhan-gateway dhan-gateway --demo
# or without Docker
uvx --from "dhan-gateway[server]" dhan-gateway --demo
```

In a second terminal, request the same option chain ten times, then ask the gateway how many requests would have gone to Dhan:

```bash
export KEY=demo-key-for-made-up-prices-only

curl -H "X-API-Key: $KEY" http://127.0.0.1:5003/api/v1/option-chain/NIFTY
for i in $(seq 9); do curl -s -o /dev/null -H "X-API-Key: $KEY" http://127.0.0.1:5003/api/v1/option-chain/NIFTY; done
curl -s -H "X-API-Key: $KEY" http://127.0.0.1:5003/metrics/prometheus | grep 'requests_total{endpoint="/optionchain",status="200"}'
# dhan_gateway_upstream_requests_total{endpoint="/optionchain",status="200"} 1.0
```

Then open <http://127.0.0.1:5003/docs> and sign in with the same key, or [connect Claude to the demo](docs/mcp.md#try-it-on-made-up-data).

The demo knows NIFTY, BANKNIFTY, FINNIFTY and SENSEX. Prices are deliberately far from the real ones (NIFTY is near 10,000), move during market hours, and every response with made-up data carries `"demo": true`. Do not use them for trading or backtesting. Token renewal is switched off. A demo ignores the credentials, database and notification settings of a real installation, and no setting can turn a real gateway into a demo.

## 60-second quickstart

You need Docker, your Dhan client ID and PIN, and TOTP enabled on your Dhan account ([how](docs/totp-setup.md)).

```bash
git clone https://github.com/n1ftyn1k/dhan-gateway.git && cd dhan-gateway
cp .env.example .env

# Fill in: DHANHQ_CLIENT_ID, DHANHQ_PIN, DHANHQ_TOTP_SECRET, and two generated secrets
# (GATEWAY_API_KEY must be at least 32 characters):
python3 -c "import secrets; print('GATEWAY_API_KEY=' + secrets.token_urlsafe(32))"
python3 -c "import secrets; print('FLASK_SECRET_KEY=' + secrets.token_hex(32))"
$EDITOR .env

docker compose up -d
```

Auto-renewal turns itself on once both `DHANHQ_TOTP_SECRET` and `DHANHQ_PIN` are set (set `AUTO_RENEWAL_ENABLED=false` to opt out). On first start the gateway sees there is no token and generates one. Check it:

```bash
export KEY=<your GATEWAY_API_KEY>

curl http://127.0.0.1:5003/health
curl -H "X-API-Key: $KEY" http://127.0.0.1:5003/api/v1/auth/status
curl -H "X-API-Key: $KEY" http://127.0.0.1:5003/api/v1/option-chain/NIFTY
# Stocks work the same way: any F&O stock in Dhan's instrument master
curl -H "X-API-Key: $KEY" http://127.0.0.1:5003/api/v1/option-chain/RELIANCE
# Which symbols are there?
curl -H "X-API-Key: $KEY" "http://127.0.0.1:5003/api/v1/symbols?q=HDFC&type=stock"
# 30-delta call for an expiry (delta is a decimal: 0.3, not 30)
curl -H "X-API-Key: $KEY" http://127.0.0.1:5003/api/v1/strike-by-delta/NIFTY/2026-12-29/0.3/CE
# Daily candles, both dates inclusive
curl -H "X-API-Key: $KEY" "http://127.0.0.1:5003/api/v1/ohlc/daily/NIFTY?from_date=2026-12-01&to_date=2026-12-10"
```

The gateway is published on `127.0.0.1:5003` only; set `GATEWAY_HOST_PORT` in `.env` to use another host port. To use Redis for the cache, set `REDIS_URL=redis://redis:6379/0` in `.env` and run `docker compose --profile redis up -d`.

Without Docker:

```bash
pip install "dhan-gateway[server]"
dhan-gateway          # reads .env from the current directory
```

## Authentication

Every route except `/health`, `/liveness` and `/ready` requires the gateway API key:

```
X-API-Key: <GATEWAY_API_KEY>
# or
Authorization: Bearer <GATEWAY_API_KEY>
```

The server refuses to start if `GATEWAY_API_KEY` is missing or shorter than 32 characters, or if `FLASK_SECRET_KEY` is missing. The browser pages (`/auth/manual` and `/docs`) ask for the key once at `/auth/login` and then use a signed session cookie. That cookie is not accepted on `/api/` routes, expires after 12 hours, and stops working as soon as the API key is changed.

## Endpoints

`{symbol}` is any index or F&O stock in Dhan's instrument master: `NIFTY`, `BANKNIFTY`, `FINNIFTY`, `MIDCPNIFTY`, `SENSEX`, `BANKEX`, `RELIANCE`, `HDFCBANK`, ... See [Symbols](#symbols). Responses are JSON: `{"success": true, "data": ..., "cache_hit": bool, "timestamp": ...}`.

| Method | Path | Description |
| --- | --- | --- |
| GET | `/api/v1/option-chain/{symbol}` | Option chain with greeks, nearest expiry |
| GET | `/api/v1/option-chain/{symbol}/{expiry}` | Option chain for an expiry (`YYYY-MM-DD`) |
| GET | `/api/v1/expiry-dates/{symbol}` | Available expiries |
| GET | `/api/v1/underlying-price/{symbol}` | Spot price of the underlying, read from the cached chain (up to `CACHE_OPTION_CHAIN_TTL` old) |
| GET | `/api/v1/strike-by-delta/{symbol}/{expiry}/{target_delta}/{option_type}` | Strike closest to a delta. `target_delta` is a decimal, `0 < delta ≤ 1`: `0.3` means "30 delta" (`30` is rejected). The sign is ignored. `option_type` is `CE` or `PE`. |
| GET | `/api/v1/symbols?q=&type=&limit=` | Search the symbols the routes above and below accept. `q` is a prefix of the symbol or name, `type` is `index` or `stock`, `limit` is 1 to 50 (default 50). |
| GET | `/api/v1/ohlc/daily/{symbol}?from_date=&to_date=` | Daily candles. Defaults: last 30 days. |
| GET | `/api/v1/ohlc/intraday/{symbol}?interval=&from_date=&to_date=` | Intraday candles (`interval` = 1, 5, 15, 25 or 60 minutes). Default: today. Max 90 days per request. |
| GET | `/api/v1/ohlc/historical/{symbol}/{from_date}/{to_date}?interval=` | Candles for a date range (`interval` = `daily` or minutes) |
| GET | `/api/v1/past-option/{symbol}/{expiry}/{strike}/{option_type}?from_date=&to_date=&interval=` | Past candles with greeks for one index option contract, since 2022 ([details](#past-option-candles)). `interval` = 1, 5, 15 or 60 minutes, default 5. Max 14 days per request. |
| GET | `/api/v1/market/status` | Whether NSE/BSE is open now, today's hours, previous and next trading day ([details](#market-calendar)) |
| GET | `/api/v1/market/day/{day}` | The same for any date (`YYYY-MM-DD`), without the open/closed flags |
| GET | `/api/v1/market/holidays?year=` | Weekday holidays and special sessions of a year. Default: the current year. |
| GET | `/api/v1/auth/status` | Token status (never returns the token) |
| POST | `/api/v1/auth/test-renewal` | Generate a new token now via TOTP + PIN |
| POST | `/api/v1/auth/manual-token` | Store a token you generated on web.dhan.co |
| POST | `/api/v1/auth/validate-token` | Check a token against Dhan without storing it |
| POST | `/api/v1/auth/initiate-oauth` | API key & secret consent flow: start it |
| POST | `/api/v1/auth/complete-oauth` | API key & secret consent flow: finish it with the `tokenId` from the redirect |
| POST | `/api/v1/auth/refresh-token` | Start a consent flow regardless of the current token |
| POST | `/api/v1/auth/test-notification` | Send a test message on all notification channels |
| POST | `/api/v1/auth/send-token-reminder` | Send the token reminder now |
| GET | `/auth/manual` | Browser page: token status, countdown, manual login flow |
| GET, POST | `/auth/login` | Browser sign-in with the gateway API key (the only `/auth/` route open without a session) |
| POST | `/auth/logout` | End the browser session |
| GET | `/auth/initiate` | Start Dhan's API key & secret consent flow (redirects to Dhan's login) |
| GET | `/auth/callback` | Redirect target for that flow. Register `<SERVICE_PUBLIC_URL>/auth/callback` as the redirect URL on Dhan. Only accepted in the browser session that called `/auth/initiate`. |
| GET | `/metrics` | JSON service metrics, including token state (API key required) |
| GET | `/metrics/prometheus` | The same kind of data for Prometheus: upstream calls, cache hits, rate-limiter waits, token expiry, renewal outcomes ([setup and alerts](docs/monitoring.md)) |
| GET | `/health` | Database and cache health (no key, read-only, nothing about the token or account) |
| GET | `/ready` | Readiness probe (no key) |
| GET | `/liveness` | Liveness probe (no key) |
| GET | `/` | Service info and endpoint index |
| GET | `/docs` | Swagger UI: browse and try the API ([details](#api-documentation)) |
| GET | `/openapi.json` | OpenAPI 3.1 document, for client generators |

Dates are `YYYY-MM-DD` and **both ends of a range are inclusive**: `from_date=2026-12-01&to_date=2026-12-10` returns candles for the 1st through the 10th. (Dhan's own daily API excludes the end date; the gateway adjusts for that.) Ranges that include today are cached for `CACHE_OPTION_CHAIN_TTL` seconds, closed ranges for `CACHE_OHLC_TTL`.

### Past option candles

What did the NIFTY 25,400 call of 29 December cost on the morning of the 21st? Dhan's past option data cannot be asked that way: it goes by distance from the market ("two strikes above, nearest week"), so the contract behind it changes from minute to minute, and it does not say which expiry it is. The gateway works out where your contract was in every minute, fetches those pieces and joins them:

```bash
curl -H "X-API-Key: $KEY" "http://127.0.0.1:5003/api/v1/past-option/NIFTY/2026-12-29/25400/CE?from_date=2026-12-21&to_date=2026-12-24&interval=15"
```

The answer has `data`, a list of candles with `open`, `high`, `low`, `close`, `volume`, `open_interest`, `spot` (the index), `implied_volatility` and the greeks, and `gaps`:

```json
"gaps": [{"from": "2026-12-22T09:15", "to": "2026-12-22T10:02", "reason": "strike too far from the market"}]
```

**Check `gaps` before you trust a backtest.** The gateway never fills in or estimates a price; it lists each missing period in IST (`to` is exclusive) with the reason:

| Reason | Meaning |
|---|---|
| `strike too far from the market` | Dhan has data for 10 strikes on each side of the market for the nearest weekly and the nearest monthly expiry, and 3 strikes for the two after them (10 until 25 November 2025). Data returns when the market does. |
| `no trade in Dhan's data` | Dhan shows no trade in the contract. It repeats the last price in many such minutes; the gateway leaves that out. Minutes without a trade inside a candle that has others are not listed. |
| `expiry too far away` | Dhan has only the three nearest weekly and monthly expiries. |
| `cannot tell this expiry from others in Dhan's data` | FINNIFTY or SENSEX before the contract is the nearest expiry, see below. |
| `no data from Dhan` | Nothing shows what happened to the contract. |
| `trading hours not known` | A special session whose hours the exchanges had not announced when this version was released. |

- **The right contract:** Dhan's data does not say which expiry it shows, and Dhan skips expiries that nobody traded that day when it counts "the second-nearest". We compared this with the daily files of NSE and BSE for every trading day from January 2022 to 24 December 2026: every NIFTY and BANKNIFTY expiry Dhan covers traded every day, and so did the nearest expiry of FINNIFTY and SENSEX. Dhan's data then matched those files on all of the random and special days we checked. Later FINNIFTY and SENSEX expiries did not, and their data can be another contract's; the gateway leaves those days out. Expiries that the exchanges moved are listed under their final date.
- **How exact:** volumes were within 1% of the exchange's on all days we compared without other gaps, and mostly equal. Dhan's candles now and then miss a few trades, so a day's high or low can differ from the exchange's.
- **Contracts:** NIFTY, BANKNIFTY, FINNIFTY and SENSEX since 2022. If the expiry was not one, the error names the nearest ones.
- **Days:** finished days only, at most 14 (calendar) days per request. A day takes 1 to 21 requests to Dhan, so an uncached fortnight takes about 10 seconds, or up to 45 where trading is thin, and longer when other requests run; the rate limiter is shared with the other candle routes. What Dhan sent is cached for `CACHE_OHLC_TTL` and shared by neighbouring strikes. If a client gives up waiting, ask again: the days already fetched are kept. The gateway runs two of these requests at a time and answers further ones with 429.
- **Volatility and greeks** are computed from the candle's close with Black-Scholes, an interest rate of 10% (which reproduces Dhan's own figures on most days) and expiry at 15:30, in the units of the live chain. They are `null` when the price has no valid volatility (below its exercise value, as deep in-the-money options often are), and when the last trade was after 15:30, when options trade on but the index has stopped. Since August 2026 that includes the last 60-minute candle.
- Dhan's [API terms](https://dhan.co/download-centre-pdf/DhanHQ_terms_and_conditions.pdf) (section 7) restrict collecting its data for purposes other than using Dhan. The gateway keeps no archive; check the terms before you build one.

### Symbols

Symbols are resolved through Dhan's [instrument list](https://docs.dhanhq.co/api/v2/instruments) (the detailed scrip master CSV, about 38 MB, public). The gateway downloads it at most once per day (in `TIMEZONE`), on startup or on the first request of the day, keeps only the indices and the stocks that have options (about 400 rows) and caches that as `instruments-YYYY-MM-DD.json` next to the SQLite database (`./data/`). Requests never wait for a refresh once a list is loaded: they keep using the previous one until the new one is in. If a download fails, the previous list stays in use and the download is retried 15 minutes later. `as_of` in `/symbols` is the day Dhan last published the file (its `Last-Modified` header); a file older than today is used, and checked once more three hours later. With no download and no cached list, `NIFTY`, `BANKNIFTY`, `FINNIFTY` and `SENSEX` still work, exactly as in v0.1.

- **Indices** resolve to Dhan's index ID in segment `IDX_I` (`NIFTY` → 13, `BANKEX` → 69). Every index in the list works for candles; `has_options` in `/symbols` tells you which ones have an option chain. Option routes answer 400 for the others.
- **F&O stocks** resolve to the NSE equity (`RELIANCE` → 2885 in `NSE_EQ`), which is both the underlying of the option chain and the instrument for candles.
- Lookups ignore case, spaces, hyphens and underscores, and accept Dhan's display names for indices: `nifty`, `Nifty 50`, `NIFTY BANK` and `bajaj_auto` all work. Responses always carry Dhan's symbol (`NIFTY`, `BANKNIFTY`, `BAJAJ-AUTO`). URL-encode symbols with special characters: `M%26M`, `INDIA%20VIX`.
- An unknown symbol is a 404 with suggestions: `Unknown symbol: RELIANCEE. Did you mean: RELIANCE? Search with GET /api/v1/symbols?q=`.

```bash
curl -H "X-API-Key: $KEY" "http://127.0.0.1:5003/api/v1/symbols?q=bank&type=index"
```

```json
{"success": true, "cache_hit": false, "timestamp": 1797230000.0, "data": {
  "count": 2, "source": "instrument-master", "as_of": "2026-12-14",
  "symbols": [
    {"symbol": "BANKEX", "name": "BSE BANKEX", "type": "index", "exchange": "BSE",
     "security_id": "69", "segment": "IDX_I", "instrument": "INDEX", "has_options": true},
    {"symbol": "BANKNIFTY", "name": "Nifty Bank", "type": "index", "exchange": "NSE",
     "security_id": "25", "segment": "IDX_I", "instrument": "INDEX", "has_options": true}
  ]}}
```

`source` is `fallback` when the gateway is running on the four built-in indices.

### Market calendar

The `/market/` routes answer "is the market open?", "is that date a trading day?" and "when is the next one?" for NSE and BSE equity and equity derivatives. Dhan's API has no holiday list for the Indian market, so the gateway ships one for 2026 and 2027, taken from exchange circulars. These routes never call Dhan and work without a Dhan token.

```bash
curl -H "X-API-Key: $KEY" http://127.0.0.1:5003/api/v1/market/status
```

```json
{"success": true, "cache_hit": false, "timestamp": 1798000200.0, "data": {
  "as_of": "2026-12-23T10:00:00+05:30", "date": "2026-12-23", "is_trading_day": true, "description": null,
  "equity": {"open": "09:15", "close": "15:30"}, "equity_open": true,
  "derivatives": {"open": "09:15", "close": "15:45"}, "derivatives_open": true,
  "previous_trading_day": "2026-12-22", "next_trading_day": "2026-12-24"}}
```

- Hours are continuous trading in IST, whatever `TIMEZONE` says. The pre-open and closing auctions are not included. The derivatives close follows the 2026 changes: 15:30 until July, 15:40 from 3 August, 15:45 from 7 December.
- **Index contracts stop at 15:30 on their expiry day** (since 7 December 2026) while the rest of the derivatives segment trades on to 15:45. `derivatives_open` describes the segment, not an expiring contract.
- From 3 August to 4 December 2026, stocks with derivatives moved to the closing auction at 15:15; `equity` shows the 15:30 close of the other stocks.
- A day with a special session (Budget Sunday, Muhurat trading) is a trading day. Until the exchanges announce its hours, they are `null`, and so are `equity_open` and `derivatives_open` on that day.
- A year without data is a 404, never an empty list. `previous_trading_day` and `next_trading_day` are `null` when they would fall outside the calendar. Other segments (currency, commodity) have different holidays and are not covered.

The exchanges can add or move a holiday at short notice. Two settings cover that without waiting for a release (comma-separated, hours in IST, restart to apply):

```bash
MARKET_EXTRA_HOLIDAYS=2027-05-18
# date open-close, with /close for derivatives if it differs; one session per date
MARKET_EXTRA_SESSIONS=2027-05-17 09:15-15:30/15:45,2027-10-29 18:00-19:15
```

An extra session replaces that day's hours and wins over any holiday, so the first two entries above move a holiday from the 17th to the 18th. Check the exchange circulars before you rely on a date.

Errors are `{"success": false, "error": "..."}` with status 400 (bad input), 401 (missing/wrong gateway key), 404 (unknown symbol or route, or a date outside the market calendar), 429 (Dhan's daily data-API cap is used up; `Retry-After` gives the seconds until it resets), 503 (the gateway has no valid Dhan token) or 500 (upstream or internal failure).

### API documentation

Open `http://127.0.0.1:5003/docs` in a browser and sign in with the gateway API key. The session only lets you read the docs: to use "Try it out", enter the key under **Authorize** as well. It stays in the page's memory and is gone after a reload. Swagger UI itself is loaded from the jsDelivr CDN, pinned by version and hash, so the page needs internet access in the browser.

`/openapi.json` describes every route above except the browser pages. Use it to generate a client in another language:

```bash
curl -s -H "X-API-Key: $KEY" http://127.0.0.1:5003/openapi.json -o dhan-gateway.json
npx openapi-typescript dhan-gateway.json -o dhan-gateway.d.ts
```

## The `dhan-token` CLI

`pip install dhan-gateway` (no `[server]` extra needed) gives you a small CLI that shares the gateway's token store. Run it with the same `.env` / `DATABASE_URL` as the server; in Docker: `docker compose exec gateway dhan-token status`.

```bash
dhan-token status   # JSON token status; exit code 0 if valid, 1 otherwise. Never prints the token.
dhan-token renew    # generate a fresh token via TOTP + PIN and store it
dhan-token get      # print the active token to stdout, for scripting
```

```bash
# Use the gateway's token with any other Dhan client
curl -H "access-token: $(dhan-token get)" https://api.dhan.co/v2/profile
```

`renew` invalidates the previous token on Dhan's side (one active token per account), and Dhan allows one generation every 2 minutes. There is intentionally no command or endpoint that prints a TOTP code.

## Use with Claude / MCP clients

`dhan-gateway-mcp` is a [Model Context Protocol](https://modelcontextprotocol.io) server that exposes the gateway's read endpoints (option chain, strike-by-delta, expiries, underlying price, OHLC, market calendar, token status) as read-only tools for Claude Desktop, Claude Code and other MCP clients. It is a separate, thin process that calls a running gateway over HTTP with the API key, so assistants share the same token, cache and rate limiter.

```bash
claude mcp add dhan-gateway -e DHAN_GATEWAY_API_KEY=<your GATEWAY_API_KEY> -- uvx dhan-gateway-mcp
```

`uvx dhan-gateway-mcp` runs the companion package [`dhan-gateway-mcp`](packages/dhan-gateway-mcp) (`pip install dhan-gateway-mcp` also works). In an environment that already has `dhan-gateway`, `pip install "dhan-gateway[mcp]"` and `python -m dhan_gateway.mcp_server` do the same.

Setup for Claude Desktop, the tool reference and security notes: [docs/mcp.md](docs/mcp.md).

The server is listed in the [official MCP Registry](https://registry.modelcontextprotocol.io) as `io.github.n1ftyn1k/dhan-gateway` and on [Glama](https://glama.ai/mcp/servers/n1ftyn1k/dhan-gateway), where you can browse its tools and quality score and try it in the [MCP Inspector](https://glama.ai/mcp/inspector).

## Python client

`pip install dhan-gateway` includes a typed client for the read endpoints. It needs only the core install, not the server extra.

```python
from dhan_gateway.client import GatewayClient

with GatewayClient() as gateway:  # reads DHAN_GATEWAY_URL (default http://127.0.0.1:5003) and DHAN_GATEWAY_API_KEY
    expiry = gateway.expiry_dates("NIFTY")["expiry_dates"][0]
    strike = gateway.strike_by_delta("NIFTY", expiry, 0.3, "CE")["strike_price"]
```

Methods: `option_chain`, `strike_by_delta`, `expiry_dates`, `underlying_price`, `ohlc_daily`, `ohlc_intraday`, `ohlc_historical`, `past_option`, `token_status`, `symbols`, `market_status`, `market_day`, `market_holidays` and `health`. Each returns the `data` object of the response, except `health()`, which returns the full `/health` body (also when it reports `unhealthy`); dates can be `datetime.date` or `YYYY-MM-DD` strings. Errors are subclasses of `GatewayError`: `BadRequestError` (400), `AuthenticationError` (401), `NotFoundError` (404), `RateLimitedError` (429, with `retry_after` in seconds), `NoTokenError` (503, no valid Dhan token) and `GatewayUnavailableError` (other 5xx, redirects, connection failures). `symbols()` needs a gateway newer than 0.1.0 and raises `NotFoundError` on older ones; the three `market_` methods need one newer than 0.3.0, `past_option()` one newer than 0.5.0.

## Configuration

All configuration is environment variables; `.env` in the working directory is loaded automatically. [`.env.example`](.env.example) documents every option.

| Variable | Default | Purpose |
| --- | --- | --- |
| `DHANHQ_CLIENT_ID` | required | Your Dhan client ID |
| `GATEWAY_API_KEY` | required | Key clients must send to the gateway (at least 32 characters) |
| `FLASK_SECRET_KEY` | required | Signs the browser session cookie |
| `DHANHQ_TOTP_SECRET` | | Base32 TOTP secret ([setup](docs/totp-setup.md)) |
| `DHANHQ_PIN` | | Dhan PIN, used with TOTP to generate tokens |
| `AUTO_RENEWAL_ENABLED` | `true` if `DHANHQ_TOTP_SECRET` and `DHANHQ_PIN` are both set, else `false` | Daily token generation + startup catch-up |
| `AUTO_RENEWAL_TIME` | `07:15` | Daily renewal time, `HH:MM` in `TIMEZONE` |
| `AUTO_RENEWAL_MAX_ATTEMPTS` | `3` | Attempts per renewal run |
| `AUTO_RENEWAL_BACKOFF_SECONDS` | `150,180` | Gaps between attempts (keep ≥ 130 s); the last value is reused for further attempts |
| `AUTO_RENEWAL_LATE_RETRY_MINUTES` | `30` | One more renewal run this long after a run fails for a transient reason (`0` = off) |
| `TIMEZONE` | `Asia/Kolkata` | IANA timezone for schedule times |
| `DATABASE_URL` | `sqlite:///./data/dhan_gateway.db` | Token + request log store (SQLite or PostgreSQL) |
| `REDIS_URL` | unset | Redis cache; unset = in-process cache |
| `CACHE_OPTION_CHAIN_TTL` | `60` | Seconds |
| `CACHE_OHLC_TTL` | `86400` | Seconds |
| `CACHE_EXPIRY_TTL` | `3600` | Seconds |
| `CACHE_UNDERLYING_PRICE_TTL` | `10` | Seconds |
| `RATE_LIMIT_OPTION_CHAIN_SECONDS` | `3.1` | Seconds between option-chain / expiry-list calls to Dhan. Dhan's limit is 3 s; the default adds 0.1 s of headroom for network jitter |
| `RATE_LIMIT_OPTION_CHAIN_SCRIPS` / `RATE_LIMIT_OPTION_CHAIN_SCRIPS_WINDOW` | `10` / `8` | Option chain: unique underlyings allowed per window (seconds) |
| `RATE_LIMIT_DATA_PER_SECOND` | `5` | Candle (data API) calls to Dhan per second (whole number, like the other per-second and per-day limits) |
| `RATE_LIMIT_DATA_PER_DAY` | `100000` | Candle calls per day; beyond it the gateway answers 429 until midnight in `TIMEZONE` |
| `RATE_LIMIT_QUOTE_PER_SECOND` | `1` | Market-quote calls per second |
| `RATE_LIMIT_OTHER_PER_SECOND` | `20` | Any other Dhan call (e.g. token validation via the profile API) |
| `RATE_LIMIT_SECONDS` | unset | Deprecated alias of `RATE_LIMIT_OPTION_CHAIN_SECONDS` (logs a warning) |
| `INSTRUMENTS_REFRESH` | `true` | Download Dhan's instrument list once a day. `false` = never download: use a cached list if there is one, else the four built-in indices |
| `INSTRUMENTS_URL` | `https://images.dhan.co/api-data/api-scrip-master-detailed.csv` | Where the instrument list comes from (must be Dhan's *detailed* CSV format) |
| `MARKET_EXTRA_HOLIDAYS` | empty | Holidays announced after this release: comma-separated `YYYY-MM-DD` dates ([details](#market-calendar)) |
| `MARKET_EXTRA_SESSIONS` | empty | Extra or changed sessions: comma-separated `YYYY-MM-DD HH:MM-HH:MM[/HH:MM]`, in IST; the optional last time is the derivatives close |
| `DHANHQ_BASE_URL` | `https://api.dhan.co/v2` | Dhan API base URL (e.g. Dhan's sandbox) |
| `SERVICE_HOST` / `SERVICE_PORT` | `127.0.0.1` / `5003` | Bind address when running `dhan-gateway` directly. Ignored under docker compose, which pins `0.0.0.0:5003` inside the container. |
| `GATEWAY_HOST_PORT` | `5003` | docker compose only: host port published on `127.0.0.1` |
| `GUNICORN_THREADS` | `4` | Request threads of the single worker |
| `SERVICE_NAME` | `dhan-gateway` | Name reported by `/health` and in webhook notifications |
| `SERVICE_PUBLIC_URL` | `http://localhost:5003` | Used for links in notifications |
| `SESSION_COOKIE_SECURE` | `true` if `SERVICE_PUBLIC_URL` starts with `https://`, else `false` | Send the browser session cookie over HTTPS only |
| `CORS_ORIGINS` | unset (CORS off) | Comma-separated origin allowlist |
| `DHANHQ_API_KEY` / `DHANHQ_API_SECRET` | | Optional API key & secret consent flow for `/auth/manual` |
| `NOTIFY_CHANNELS` | unset | Any of `smtp`, `webhook`, `telegram` |
| `NOTIFY_REMINDER_TIME` | `07:30` | Daily "token expired" reminder |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_STARTTLS`, `SMTP_USERNAME`, `SMTP_PASSWORD`, `SMTP_FROM`, `SMTP_TO` | | SMTP channel |
| `NOTIFY_WEBHOOK_URL` | | Webhook channel: JSON POST `{"source", "subject", "body", "text"}` |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | | Telegram channel |
| `LOG_LEVEL` | `INFO` | |

### How renewal works

With auto-renewal on, the gateway calls Dhan's `generateAccessToken` once a day at `AUTO_RENEWAL_TIME`. Transient failures (timeouts, "Invalid TOTP", Dhan's 2-minute limit) are retried up to `AUTO_RENEWAL_MAX_ATTEMPTS` times, then once more `AUTO_RENEWAL_LATE_RETRY_MINUTES` later. Other errors, such as a wrong PIN, are not retried. On startup it runs a catch-up if there is no valid token or there has been no successful renewal today after the scheduled time. You get a notification on success or failure, plus a daily reminder while the token is expired.

**Run exactly one gateway process.** The scheduler lives inside the server process. `dhan-gateway` (and the Docker image) start gunicorn with one worker and several threads. If you launch gunicorn yourself with `--workers 2`, two schedulers will both try to renew, and the second attempt hits Dhan's 2-minute limit. Scale with threads (`GUNICORN_THREADS`), not workers or replicas.

## Security notes

This service holds credentials that can generate a trading session for your account. Treat it accordingly.

- **Never expose it directly to the internet.** The compose file binds to `127.0.0.1`. For remote access put it behind a reverse proxy with TLS **and** its own authentication (basic auth, mTLS, Cloudflare Access, a VPN). See [docs/deployment.md](docs/deployment.md). The API key is a second layer, not the only one: there is no brute-force throttling built in.
- **Key handling.** Generate `GATEWAY_API_KEY` and `FLASK_SECRET_KEY` randomly (commands above), keep them only in `.env` (mode `600`, never committed), and rotate by changing the value and restarting; that also ends all browser sessions. All clients share one key in v0.1.
- **Secrets at rest.** The access token is stored unencrypted in the database, and the PIN and TOTP secret live in the environment. Protect the host, the `.env` file and the data volume.
- **What is never exposed.** No endpoint returns the access token, the PIN, the TOTP secret or a TOTP code, and they are not written to logs or the request log, at any `LOG_LEVEL`. Market-data routes return generic error messages; the `/api/v1/auth/*` routes can pass on Dhan's own error text (for example "Invalid TOTP") so you can fix your setup.
- **Logs.** The access log records paths without query strings. HTTP client libraries are kept at WARNING even when `LOG_LEVEL=DEBUG`, because their debug output includes request URLs.
- **Static IP.** Dhan requires a whitelisted static IP for order placement APIs. v0.1 does not place orders, but if you use `dhan-token get` to place them yourself, that rule applies to you.
- Found a vulnerability? See [SECURITY.md](SECURITY.md); please do not open a public issue.

## Limitations

- **No brute-force throttling.** Wrong API keys and failed `/auth/login` attempts are not rate-limited or locked out. Use a long random key (32+ characters is enforced) and keep the gateway behind a proxy or private network.
- **Single account, single key.** One Dhan account per gateway and one shared API key for all clients; no per-client keys, scopes or audit trail.
- **Single process.** No horizontal scaling; the in-process cache and rate limiter are per process.
- **Token expiry source.** Expiry is read from the token's JWT `exp` claim. If that is ever unreadable the gateway falls back to Dhan's `expiryTime` field, which carries no UTC offset; it is interpreted as Indian time, which is inferred from Dhan's examples and not confirmed by their documentation.
- **Rate-limit state is in memory.** The `RATE_LIMIT_*` settings default to Dhan's documented limits, with 0.1 s of headroom on the option-chain interval (`0` turns one off), and are enforced per process: the daily data-API count restarts from zero when the gateway restarts, and calls made to Dhan outside the gateway are not counted. Dhan does not document when its daily count resets; the gateway assumes midnight in `TIMEZONE`. The option-chain interval applies to the whole bucket (chains and expiry lists for all symbols), which is stricter than Dhan requires.
- **Underlying price freshness.** `/underlying-price` is taken from the cached option chain, so it can lag by up to `CACHE_OPTION_CHAIN_TTL`.
- **Symbols.** Indices and F&O stocks only: no commodities (MCX), currencies, or stocks without options. Stocks resolve to their NSE listing. On a first start with no cached list, requests wait up to 15 seconds for the download and then use the four built-in indices until it finishes.
- Read-only market data, token stored unencrypted (see above).

## Roadmap

Next candidates: storage plugins, websocket relay, multi-account. Details and good first issues: [docs/ROADMAP.md](docs/ROADMAP.md).

## Contributing

Issues and pull requests are welcome; start with [CONTRIBUTING.md](CONTRIBUTING.md). Development setup is three commands:

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e ".[server,dev]"
ruff check . && pytest -q
```

Tests run fully offline; nothing talks to Dhan.

## License and disclaimer

[MIT](LICENSE).

Unofficial. Not affiliated with or endorsed by Dhan / Raise Securities. Not financial advice. Use at your own risk; you are responsible for compliance with Dhan's terms and SEBI rules.
