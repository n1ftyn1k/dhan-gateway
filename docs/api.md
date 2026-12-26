# API

REST endpoints of the gateway. Option chains and candles need Dhan's [Data API plan](https://docs.dhanhq.co/pricing). The running gateway also serves this as [OpenAPI and Swagger UI](#openapi-and-swagger-ui).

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
| GET | `/api/v1/ohlc/intraday/{symbol}?interval=&from_date=&to_date=` | Intraday candles (`interval` = 1, 5, 15, 25 or 60 minutes). Default: today. `to_date` can be at most 90 days after `from_date`. |
| GET | `/api/v1/ohlc/historical/{symbol}/{from_date}/{to_date}?interval=` | Candles for a date range (`interval` = `daily` or minutes) |
| GET | `/api/v1/past-option/{symbol}/{expiry}/{strike}/{option_type}?from_date=&to_date=&interval=` | Past candles with greeks for one index option contract, since 2022. Newer than 0.5.0 ([details](past-options.md)). `interval` = 1, 5, 15 or 60 minutes, default 5. Max 14 days per request. |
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
| GET | `/metrics/prometheus` | The same kind of data for Prometheus: upstream calls, cache hits, rate-limiter waits, token expiry, renewal outcomes ([setup and alerts](monitoring.md)) |
| GET | `/health` | Database and cache health (no key, read-only, nothing about the token or account) |
| GET | `/ready` | Readiness probe (no key) |
| GET | `/liveness` | Liveness probe (no key) |
| GET | `/` | Service info and endpoint index |
| GET | `/docs` | Swagger UI: browse and try the API ([details](#openapi-and-swagger-ui)) |
| GET | `/openapi.json` | OpenAPI 3.1 document, for client generators |

Dates are `YYYY-MM-DD` and **both ends of a range are inclusive**: `from_date=2026-12-01&to_date=2026-12-10` returns candles for the 1st through the 10th. (Dhan's own daily API excludes the end date; the gateway adjusts for that.) Ranges that include today are cached for `CACHE_OPTION_CHAIN_TTL` seconds, closed ranges for `CACHE_OHLC_TTL`.

## Examples

```bash
# A demo knows only NIFTY, BANKNIFTY, FINNIFTY and SENSEX
export KEY='your GATEWAY_API_KEY'

# Any F&O stock works like an index
curl -H "X-API-Key: $KEY" http://127.0.0.1:5003/api/v1/option-chain/RELIANCE
# Which symbols are there?
curl -H "X-API-Key: $KEY" "http://127.0.0.1:5003/api/v1/symbols?q=HDFC&type=stock"
# 30-delta call: take <expiry> from the first request
curl -H "X-API-Key: $KEY" http://127.0.0.1:5003/api/v1/expiry-dates/NIFTY
curl -H "X-API-Key: $KEY" http://127.0.0.1:5003/api/v1/strike-by-delta/NIFTY/<expiry>/0.3/CE
# Daily candles, both dates inclusive
curl -H "X-API-Key: $KEY" "http://127.0.0.1:5003/api/v1/ohlc/daily/NIFTY?from_date=2026-12-01&to_date=2026-12-10"
```

## Errors

Errors are `{"success": false, "error": "..."}` with status 400 (bad input), 401 (missing/wrong gateway key), 404 (unknown symbol or route, or a date outside the market calendar), 429 (Dhan's daily data-API cap is used up, or two past-option requests are already running; `Retry-After` gives the seconds to wait), 503 (the gateway has no valid Dhan token) or 500 (upstream or internal failure).

## Symbols

Symbols are resolved through Dhan's [instrument list](https://docs.dhanhq.co/api/v2/instruments) (the detailed scrip master CSV, about 38 MB, public). The gateway downloads it at most once per day (in `TIMEZONE`), on startup or on the first request of the day, keeps only the indices and the stocks that have options (about 400 rows) and caches that as `instruments-YYYY-MM-DD.json` next to the SQLite database (`./data/`). Requests never wait for a refresh once a list is loaded: they keep using the previous one until the new one is in. If a download fails, the previous list stays in use and the download is retried 15 minutes later. `as_of` in `/symbols` is the day Dhan last published the file (its `Last-Modified` header); a file older than today is used, and checked once more three hours later. With no download and no cached list, `NIFTY`, `BANKNIFTY`, `FINNIFTY` and `SENSEX` still work.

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

## Market calendar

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

### Changes after a release

The exchanges can add or move a holiday at short notice. Two settings cover that without waiting for a release (comma-separated, hours in IST, restart to apply):

```bash
MARKET_EXTRA_HOLIDAYS=2027-05-18
## date open-close, with /close for derivatives if it differs; one session per date
MARKET_EXTRA_SESSIONS=2027-05-17 09:15-15:30/15:45,2027-10-29 18:00-19:15
```

An extra session replaces that day's hours and wins over any holiday, so the first two entries above move a holiday from the 17th to the 18th. Check the exchange circulars before you rely on a date.

## OpenAPI and Swagger UI

Open `http://127.0.0.1:5003/docs` in a browser and sign in with the gateway API key. The session only lets you read the docs: to use "Try it out", enter the key under **Authorize** as well. It stays in the page's memory and is gone after a reload. Swagger UI itself is loaded from the jsDelivr CDN, pinned by version and hash, so the page needs internet access in the browser.

`/openapi.json` describes every route above except the browser pages. Use it to generate a client in another language:

```bash
curl -s -H "X-API-Key: $KEY" http://127.0.0.1:5003/openapi.json -o dhan-gateway.json
npx openapi-typescript dhan-gateway.json -o dhan-gateway.d.ts
```
