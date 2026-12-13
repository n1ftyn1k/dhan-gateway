# Roadmap

v0.1 is deliberately small: token ownership and renewal, option chain / expiry / OHLC endpoints for four indices, caching, one global rate limiter, notifications. This page lists where it goes next. Nothing here is a promise; priorities follow what users ask for. Open an issue before starting anything large.

## v0.2 candidates

- **MCP server.** Expose the gateway's read endpoints as Model Context Protocol tools so AI assistants can query option chains and token status through the same key, cache and rate limiter.
- **Storage plugins.** A small interface for the token store so it can live somewhere other than SQL (an encrypted file, a secrets manager), and optional encryption at rest for the stored token.
- **OpenAPI spec.** A generated OpenAPI 3 document and Swagger UI at `/docs`, so clients can be generated and the endpoint table stops being hand-maintained.
- **Prometheus metrics.** `/metrics` is JSON today. Add a Prometheus text endpoint: upstream calls, cache hit ratio, rate-limiter wait time, token seconds-to-expiry, renewal outcomes.
- **Instrument-master symbol resolution.** Replace the hard-coded four-index map with Dhan's instrument master (scrip master CSV), downloaded and cached daily, so any index, stock or F&O underlying resolves by symbol.
- **10-scrips / 8-seconds limiter.** Dhan limits the option chain to 1 request per 3 s *and* 10 unique scrips per 8 s. v0.1 enforces only a global gap; add per-endpoint buckets (option chain, data 5/s + 100k/day, quote 1/s) including the unique-scrip window.
- **Websocket relay.** One upstream Dhan market-feed connection fanned out to many local websocket/SSE clients.
- **Multi-account.** Several Dhan accounts in one gateway, each with its own credentials, token, limiter and API key scope.

Also under consideration: brute-force throttling for the API key and login page, trading endpoints (orders, positions, funds) behind an explicit opt-in flag, per-client API keys with scopes, and on-demand renewal when a request finds the token expired.

## Good first issues

Each item below is self-contained and can be turned into a GitHub issue as written.

### Notifier variants (Slack, Discord, richer Telegram/SMTP)

`src/dhan_gateway/notifier.py` defines a 1-method `Notifier` interface with SMTP, webhook and Telegram implementations. Add a Slack and/or Discord notifier, Markdown formatting for Telegram, or implicit-TLS SMTP (port 465).
Follow the existing pattern: config in `config.py`, entry in `.env.example`, a test with a mocked transport in `tests/test_notifier.py`. Never log URLs or tokens.

### MIDCPNIFTY and BANKEX symbols

Supported symbols are a hard-coded map in `dhanhq_client.py` (`security_mappings`) plus `SUPPORTED_SYMBOLS` in `routes/_common.py`. Add MIDCPNIFTY and BANKEX with the correct security IDs and segments from Dhan's instrument master.
Bonus: derive the route list from the client map so there is one source of truth. Include a mapping test.

### Example clients: curl, Node, n8n, Google Sheets

Add an `examples/` directory with minimal, working clients: a curl cheat-sheet, a Node `fetch` script, an importable n8n workflow (HTTP Request node with header auth), and a Google Apps Script function that pulls an option chain into a sheet.
Each example should read the gateway URL and API key from configuration, not hard-code them.

### Helm chart / systemd unit

Ship the systemd unit from `docs/deployment.md` as a file under `deploy/systemd/`, and/or a minimal Helm chart under `deploy/helm/`.
The chart must enforce a single replica with a `Recreate` strategy (the scheduler must not run twice), take secrets from an existing `Secret`, and mount a PVC at `/app/data`.

### Grafana dashboard

Once Prometheus metrics exist (see v0.2), add a dashboard JSON under `deploy/grafana/`: token time-to-expiry, renewal success/failure, upstream request rate vs. limits, cache hit ratio, latency.
Until then, a dashboard built on the JSON `/metrics` endpoint via the Infinity datasource is also welcome.

### Tests for cache_manager and OHLC

`tests/test_cache.py` covers the in-process fallback only. Add tests for the Redis path (mock the client), cache key construction and per-type TTLs. `tests/test_market_routes.py` covers the main OHLC paths; extend it with default date handling, intraday upstream payloads and the response mapping in `get_historical_data`.
All offline: patch `dhanhq_client._make_request`.

### Type hints + mypy

Most functions have hints but they are unchecked and use legacy `typing.Dict`/`Optional` forms. Modernise to built-in generics, fill the gaps, add a `mypy` configuration to `pyproject.toml` and a CI step.
Do it module by module in small PRs; start with `config.py`, `security.py` and `notifier.py`.

### Dark-mode manual token page

The page at `/auth/manual` (templates in `routes/auth_manual.py`) is light-only. Add a `prefers-color-scheme: dark` palette for the status, login, success and error pages, keeping badge colours readable.
Pure CSS; no build step, no external assets (the page must work offline).
