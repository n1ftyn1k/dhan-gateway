# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.6.0] - 2026-12-26

### Added

- Past candles for one index option contract, since 2022 (SENSEX: May 2023): `GET /api/v1/past-option/{symbol}/{expiry}/{strike}/{option_type}`, for NIFTY, BANKNIFTY, FINNIFTY and SENSEX, with open interest, the index, implied volatility and greeks. Dhan's own data goes by distance from the market; the gateway follows the contract through it and lists every period without data or trades in `gaps`.
- `GatewayClient.past_option()` and the MCP tool `get_past_option`.
- The demo has made-up past contracts.

### Changed

- The in-memory cache holds at most some 64 MB; beyond that the oldest entries make room. Redis is not affected.
- The demo computes option prices and greeks with an interest rate of 10% instead of 6%, like past options, and it closes on the holidays since 2022. Its made-up prices differ from 0.5.0.
- The README is a short introduction; endpoints, settings, past options and the Python client have their own pages in `docs/`, and the security notes are in `SECURITY.md`. Its links work on PyPI too.

## [0.5.0] - 2026-12-26

### Added

- Demo mode: `dhan-gateway --demo` runs the gateway on made-up prices for NIFTY, BANKNIFTY, FINNIFTY and SENSEX, without a Dhan account or any settings. Routes, cache, rate limiter, metrics, API docs, client and MCP server work as usual; token actions answer 403. Responses with made-up data carry `"demo": true`, `GatewayClient` warns once, and MCP results start with a note. A demo does not use the credentials, database, cache or notification settings of a real installation, and no setting can turn a real gateway into a demo.
- `dhan-gateway --help`.

### Changed

- `dhan-gateway` refuses unknown arguments; it used to ignore them.
- The gateway refuses to start with the public demo key as `GATEWAY_API_KEY`.
- The OpenAPI document describes what only a demo sends: the optional `demo` property and a 403 for the token actions.

## [0.4.0] - 2026-12-23

### Added

- Market calendar for NSE/BSE equity and equity derivatives, 2026 and 2027: `GET /api/v1/market/status` (open now?), `/api/v1/market/day/{day}` and `/api/v1/market/holidays`, with holidays, special sessions, session hours and the previous and next trading day. Works without a Dhan token. `MARKET_EXTRA_HOLIDAYS` and `MARKET_EXTRA_SESSIONS` add changes announced between releases.
- `GatewayClient.market_status()`, `market_day()` and `market_holidays()`.
- MCP tools `get_market_status` and `get_market_holidays`.
- Python 3.14 and 3.15 are tested and supported.

### Changed

- The Docker image runs on Python 3.15 (was 3.13). (#31)

### Security

- Every response carries `X-Content-Type-Options: nosniff`.

## [0.3.0] - 2026-12-19

### Added

- `GET /openapi.json`: an OpenAPI 3.1 document generated from the routes, for client generators, and Swagger UI at `GET /docs`. Both need the API key or a browser session from `/auth/login`.
- `GET /metrics/prometheus`: metrics in the Prometheus text format. Requests to Dhan by endpoint and status with their duration, cache hits and misses, rate-limiter waits and daily cap, token expiry, and the count and time of renewals by outcome. Needs the API key. Scrape configuration and alert rules are in [docs/monitoring.md](docs/monitoring.md). Adds `prometheus-client` (no dependencies of its own) to the core install. (#4)
- `StrikeDetails`: a type for the `details` of `GatewayClient.strike_by_delta()`.

### Changed

- The endpoint index at `/` is generated from the OpenAPI document: path parameters carry their real names, and `api_docs` points to `/docs`.
- `OptionChain`, `OptionQuote`, `SymbolInfo` and `TokenStatus` in `dhan_gateway.client` mark the fields the gateway always returns as required.

### Fixed

- An expiry that is not a `YYYY-MM-DD` date is now a 400. It used to be sent to Dhan, retried, and returned as a 500.
- A missing or malformed JSON body on the `/api/v1/auth/` routes is now a 400 (was a 500).
- A `null` in Dhan's option chain is read as 0, like a missing field. It used to reach clients as `null`, or fail the request with a 500.

## [0.2.0] - 2026-12-15

### Added

- `dhan-gateway-mcp`: a Model Context Protocol server (new companion package `dhan-gateway-mcp`, or the `[mcp]` extra with `python -m dhan_gateway.mcp_server`) that exposes the gateway's read endpoints as eight read-only tools for Claude and other MCP clients. It is a separate process that calls a running gateway over HTTP with the API key; stdio transport by default, optional `streamable-http` bound to `127.0.0.1`. See [docs/mcp.md](docs/mcp.md).
- `server.json` manifest for the official MCP registry, and a release job that publishes `dhan-gateway-mcp` to PyPI alongside `dhan-gateway`.
- Per-endpoint upstream rate limits matching Dhan's documented categories: option chain (1 request per 3 s plus 10 unique underlyings per 8 s), data APIs (5 per second, 100,000 per day), market quote (1 per second) and everything else (20 per second). Configured with the new `RATE_LIMIT_*` settings. (#6)
- HTTP 429 with an explanatory message and a `Retry-After` header when the daily data-API cap is used up; the count resets at midnight in `TIMEZONE`.
- `rate_limits` section in `/metrics`: requests, waits, total wait time and rejections per bucket.
- Symbol resolution through Dhan's instrument master: every route that takes a `{symbol}` now accepts any index (MIDCPNIFTY, BANKEX, ...) or F&O stock (RELIANCE, HDFCBANK, ...), case-insensitively and with Dhan's display names as aliases (`Nifty 50`). The list is downloaded once a day, reduced to about 400 underlyings and cached in the data directory; without it the four v0.1 indices keep working.
- `GET /api/v1/symbols?q=&type=index|stock&limit=`: search the supported underlyings with their security ID and segment.
- OHLC routes serve equity candles for F&O stocks.
- `INSTRUMENTS_URL` and `INSTRUMENTS_REFRESH` settings.
- `dhan_gateway.client.GatewayClient`: a typed Python client for the read endpoints, included in the core install (no server dependencies), with one exception type per failure mode (`AuthenticationError`, `NoTokenError`, `BadRequestError`, `NotFoundError`, `RateLimitedError`, `GatewayUnavailableError`).

### Changed

- OHLC calls no longer wait for the option-chain interval; each Dhan API category has its own limiter.
- `RATE_LIMIT_SECONDS=0` no longer turns all upstream rate limiting off: it only affects the option-chain interval. Set the per-bucket `RATE_LIMIT_*` settings to `0` to turn the data, quote and other limits off.
- The server refuses to start when a `RATE_LIMIT_*` setting is not a valid non-negative number.
- An unknown symbol is now a 404 with suggestions (was a 400 `Unsupported symbol`).
- Option routes return 400 for an index that has no listed options.
- Responses carry Dhan's canonical symbol when the request used an alias or another spelling.

### Deprecated

- `RATE_LIMIT_SECONDS`: still honoured as the option-chain interval, with a startup warning. Use `RATE_LIMIT_OPTION_CHAIN_SECONDS`.

## [0.1.0] - 2026-12-14

First public release.

### Added

- REST endpoints for option chain (with greeks), expiry dates, underlying price, strike-by-delta and daily/intraday/historical OHLC for NIFTY, BANKNIFTY, FINNIFTY and SENSEX.
- Token ownership: daily automatic token generation through Dhan's `generateAccessToken` API (client ID + PIN + TOTP) with retry/backoff, startup catch-up, and renewal tracking.
- Browser page (`/auth/manual`) with token status and the API key & secret consent flow as a manual fallback.
- `dhan-token` CLI with `status`, `renew` and `get`.
- Mandatory gateway API key (`X-API-Key` or `Authorization: Bearer`, at least 32 characters) on every route except `/health`, `/liveness` and `/ready`; signed-session login for the browser page (12-hour sessions that end when the key is rotated); the server refuses to start without `GATEWAY_API_KEY` and a non-default `FLASK_SECRET_KEY`.
- Token and request-log storage via SQLAlchemy on SQLite (default, `./data/`) or PostgreSQL; tables are created on startup.
- Response cache in Redis, or in-process when `REDIS_URL` is not set.
- Global upstream rate limiter (default 3.1 s between Dhan calls, retries included) and single-flight on option-chain cache misses.
- Inclusive date ranges on all OHLC endpoints; ranges that include today are cached briefly.
- Notifications over SMTP, generic JSON webhook and Telegram (`NOTIFY_CHANNELS`) for renewal success/failure and expired-token reminders.
- Docker image (non-root, healthcheck) and `docker-compose.yml` bound to `127.0.0.1`, with Redis behind an optional profile.
- CORS disabled by default; `CORS_ORIGINS` allowlist.
- Documentation: README, TOTP setup, deployment guide, roadmap.

### Security

- No endpoint or log line exposes the access token, PIN, TOTP secret or TOTP codes, at any log level; the access log omits query strings. The one command that prints the access token is `dhan-token get`, for use in scripts.
- `/health` is read-only and reports nothing about the token.

[Unreleased]: https://github.com/n1ftyn1k/dhan-gateway/compare/v0.6.0...HEAD
[0.6.0]: https://github.com/n1ftyn1k/dhan-gateway/compare/v0.5.0...v0.6.0
[0.5.0]: https://github.com/n1ftyn1k/dhan-gateway/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/n1ftyn1k/dhan-gateway/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/n1ftyn1k/dhan-gateway/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/n1ftyn1k/dhan-gateway/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/n1ftyn1k/dhan-gateway/releases/tag/v0.1.0
