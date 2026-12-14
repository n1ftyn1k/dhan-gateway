# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- `dhan-gateway-mcp`: a Model Context Protocol server (new companion package `dhan-gateway-mcp`, or the `[mcp]` extra with `python -m dhan_gateway.mcp_server`) that exposes the gateway's read endpoints as eight read-only tools for Claude and other MCP clients. It is a separate process that calls a running gateway over HTTP with the API key; stdio transport by default, optional `streamable-http` bound to `127.0.0.1`. See [docs/mcp.md](docs/mcp.md).
- `server.json` manifest for the official MCP registry, and a release job that publishes `dhan-gateway-mcp` to PyPI alongside `dhan-gateway`.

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

- No endpoint, CLI command or log line exposes the access token, PIN, TOTP secret or TOTP codes, at any log level; the access log omits query strings.
- `/health` is read-only and reports nothing about the token.

[Unreleased]: https://github.com/n1ftyn1k/dhan-gateway/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/n1ftyn1k/dhan-gateway/releases/tag/v0.1.0
