# dhan-gateway

[![CI](https://github.com/n1ftyn1k/dhan-gateway/actions/workflows/ci.yml/badge.svg)](https://github.com/n1ftyn1k/dhan-gateway/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/github/license/n1ftyn1k/dhan-gateway)](LICENSE)
[![PyPI](https://img.shields.io/pypi/v/dhan-gateway)](https://pypi.org/project/dhan-gateway/)
[![Python versions](https://img.shields.io/pypi/pyversions/dhan-gateway)](https://pypi.org/project/dhan-gateway/)

**A self-hosted REST gateway for the DhanHQ v2 API: one small service owns your Dhan access token, renews it every day via TOTP, and caches and rate-limits market data for all your clients.**

> Unofficial. Not affiliated with or endorsed by Dhan / Raise Securities. Not financial advice. Use at your own risk; you are responsible for compliance with Dhan's terms and SEBI rules.

## Why

The DhanHQ API is good, but three properties make it awkward once you have more than one program talking to it:

- **Tokens expire every 24 hours.** Something has to generate a new one every day.
- **Only one token is active at a time.** Generating a token in one bot invalidates the token every other bot is using.
- **Rate limits are strict and per account.** The option chain allows 1 request every 3 seconds; data APIs 5 per second and 100,000 per day; quotes 1 per second. Two uncoordinated clients will trip them.

dhan-gateway solves this by putting one process in front of the API:

- It is the **only** thing that holds the access token. It generates a fresh one daily with Dhan's official `generateAccessToken` API (client ID + PIN + TOTP), retries on failure, catches up after downtime, and notifies you (SMTP, webhook or Telegram) if renewal fails.
- Your trading bots, n8n workflows, Google Sheets scripts and Node services call the gateway over plain HTTP with one static API key. None of them ever see a Dhan credential.
- Responses are cached (Redis, or in-process with zero setup) and upstream calls are serialised behind a rate limiter, so ten clients polling the NIFTY option chain cost one upstream request per minute.

## When NOT to use it

- **You have a single Python script.** Use the official SDK ([`dhanhq`](https://github.com/dhan-oss/DhanHQ-py)) directly. A gateway is one more thing to run.
- **You need order placement, positions, funds or live websocket feeds through the gateway.** v0.1 exposes option chain, expiries and OHLC only. See the [roadmap](docs/ROADMAP.md). You can still use the gateway purely as a token keeper (`dhan-token get`) and call those APIs yourself.
- **You need sub-second data.** The gateway deliberately trades freshness for staying inside rate limits.
- **You can't keep a service private.** It holds broker credentials. If you cannot run it on a machine you control, behind a firewall or an authenticating reverse proxy, don't run it.

## 60-second quickstart

You need Docker, your Dhan client ID and PIN, and TOTP enabled on your Dhan account ([how](docs/totp-setup.md)).

```bash
git clone https://github.com/n1ftyn1k/dhan-gateway.git && cd dhan-gateway
cp .env.example .env

# Fill in: DHANHQ_CLIENT_ID, DHANHQ_PIN, DHANHQ_TOTP_SECRET, and two generated secrets:
python3 -c "import secrets; print('GATEWAY_API_KEY=' + secrets.token_urlsafe(32))"
python3 -c "import secrets; print('FLASK_SECRET_KEY=' + secrets.token_hex(32))"
$EDITOR .env

docker compose up -d
```

On first start the gateway sees there is no token and generates one. Check it:

```bash
export KEY=<your GATEWAY_API_KEY>

curl http://127.0.0.1:5003/health
curl -H "X-API-Key: $KEY" http://127.0.0.1:5003/api/v1/auth/status
curl -H "X-API-Key: $KEY" http://127.0.0.1:5003/api/v1/option-chain/NIFTY
```

The gateway listens on `127.0.0.1:5003` only. To use Redis for the cache, set `REDIS_URL=redis://redis:6379/0` in `.env` and run `docker compose --profile redis up -d`.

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

The server refuses to start if `GATEWAY_API_KEY` or `FLASK_SECRET_KEY` is missing. The browser page at `/auth/manual` asks for the key once at `/auth/login` and then uses a signed session cookie; that cookie is not accepted on `/api/` routes.

## Endpoints

Supported symbols in v0.1: `NIFTY`, `BANKNIFTY`, `FINNIFTY`, `SENSEX`. Responses are JSON: `{"success": true, "data": ..., "cache_hit": bool, "timestamp": ...}`.

| Method | Path | Description |
| --- | --- | --- |
| GET | `/api/v1/option-chain/{symbol}` | Option chain with greeks, nearest expiry |
| GET | `/api/v1/option-chain/{symbol}/{expiry}` | Option chain for an expiry (`YYYY-MM-DD`) |
| GET | `/api/v1/expiry-dates/{symbol}` | Available expiries |
| GET | `/api/v1/underlying-price/{symbol}` | Spot price of the underlying |
| GET | `/api/v1/strike-by-delta/{symbol}/{expiry}/{delta}/{CE\|PE}` | Strike closest to a delta (e.g. `0.3`) |
| GET | `/api/v1/ohlc/daily/{symbol}?from_date=&to_date=` | Daily candles |
| GET | `/api/v1/ohlc/intraday/{symbol}?interval=&from_date=&to_date=` | Intraday candles (1, 5, 15, 25, 60 min) |
| GET | `/api/v1/ohlc/historical/{symbol}/{from_date}/{to_date}?interval=` | Candles for a date range |
| GET | `/api/v1/auth/status` | Token status (never returns the token) |
| POST | `/api/v1/auth/test-renewal` | Generate a new token now via TOTP + PIN |
| POST | `/api/v1/auth/manual-token` | Store a token you generated on web.dhan.co |
| POST | `/api/v1/auth/validate-token` | Check a token against Dhan without storing it |
| POST | `/api/v1/auth/initiate-oauth`, `/complete-oauth`, `/refresh-token` | API key & secret consent flow |
| POST | `/api/v1/auth/test-notification` | Send a test message on all notification channels |
| POST | `/api/v1/auth/send-token-reminder` | Send the token reminder now |
| GET | `/auth/manual` | Browser page: token status, countdown, manual login flow |
| GET | `/metrics` | JSON service metrics (API key required) |
| GET | `/health`, `/ready`, `/liveness` | Probes (no key, no account detail) |
| GET | `/` | Service info and endpoint index |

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

## Configuration

All configuration is environment variables; `.env` in the working directory is loaded automatically. [`.env.example`](.env.example) documents every option.

| Variable | Default | Purpose |
| --- | --- | --- |
| `DHANHQ_CLIENT_ID` | required | Your Dhan client ID |
| `GATEWAY_API_KEY` | required | Key clients must send to the gateway |
| `FLASK_SECRET_KEY` | required | Signs the browser session cookie |
| `DHANHQ_TOTP_SECRET` | | Base32 TOTP secret ([setup](docs/totp-setup.md)) |
| `DHANHQ_PIN` | | Dhan PIN, used with TOTP to generate tokens |
| `AUTO_RENEWAL_ENABLED` | `false` | Daily token generation + startup catch-up |
| `AUTO_RENEWAL_TIME` | `07:15` | Daily renewal time, `HH:MM` in `TIMEZONE` |
| `AUTO_RENEWAL_MAX_ATTEMPTS` | `3` | Attempts per renewal run |
| `AUTO_RENEWAL_BACKOFF_SECONDS` | `150,180` | Gaps between attempts (keep ≥ 130 s) |
| `TIMEZONE` | `Asia/Kolkata` | IANA timezone for schedule times |
| `DATABASE_URL` | `sqlite:///./data/dhan_gateway.db` | Token + request log store (SQLite or PostgreSQL) |
| `REDIS_URL` | unset | Redis cache; unset = in-process cache |
| `CACHE_OPTION_CHAIN_TTL` | `60` | Seconds |
| `CACHE_OHLC_TTL` | `86400` | Seconds |
| `CACHE_EXPIRY_TTL` | `3600` | Seconds |
| `CACHE_UNDERLYING_PRICE_TTL` | `10` | Seconds |
| `RATE_LIMIT_SECONDS` | `3.1` | Minimum gap between upstream Dhan calls |
| `SERVICE_HOST` / `SERVICE_PORT` | `127.0.0.1` / `5003` | Bind address (the Docker image binds `0.0.0.0` inside the container) |
| `SERVICE_PUBLIC_URL` | `http://localhost:5003` | Used for links in notifications |
| `SESSION_COOKIE_SECURE` | `false` | Set `true` when served over HTTPS |
| `CORS_ORIGINS` | unset (CORS off) | Comma-separated origin allowlist |
| `DHANHQ_API_KEY` / `DHANHQ_API_SECRET` | | Optional API key & secret consent flow for `/auth/manual` |
| `NOTIFY_CHANNELS` | unset | Any of `smtp`, `webhook`, `telegram` |
| `NOTIFY_REMINDER_TIME` | `07:30` | Daily "token expired" reminder |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_STARTTLS`, `SMTP_USERNAME`, `SMTP_PASSWORD`, `SMTP_FROM`, `SMTP_TO` | | SMTP channel |
| `NOTIFY_WEBHOOK_URL` | | Webhook channel: JSON POST `{"source", "subject", "body", "text"}` |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | | Telegram channel |
| `LOG_LEVEL` | `INFO` | |

### How renewal works

With `AUTO_RENEWAL_ENABLED=true` the gateway calls Dhan's `generateAccessToken` once a day at `AUTO_RENEWAL_TIME`, retrying transient failures. On startup it runs a catch-up if there is no valid token or today's run was missed. You get a notification on success or failure, plus a daily reminder while the token is expired.

**Run exactly one gateway process.** The scheduler lives inside the server process. `dhan-gateway` (and the Docker image) start gunicorn with one worker and several threads. If you launch gunicorn yourself with `--workers 2`, two schedulers will both try to renew, and the second attempt hits Dhan's 2-minute limit. Scale with threads (`GUNICORN_THREADS`), not workers or replicas.

## Security notes

This service holds credentials that can generate a trading session for your account. Treat it accordingly.

- **Never expose it directly to the internet.** The compose file binds to `127.0.0.1`. For remote access put it behind a reverse proxy with TLS **and** its own authentication (basic auth, mTLS, Cloudflare Access, a VPN). See [docs/deployment.md](docs/deployment.md). The API key is a second layer, not the only one: there is no brute-force throttling built in.
- **Key handling.** Generate `GATEWAY_API_KEY` and `FLASK_SECRET_KEY` randomly (commands above), keep them only in `.env` (mode `600`, never committed), and rotate by changing the value and restarting. All clients share one key in v0.1.
- **Secrets at rest.** The access token is stored unencrypted in the database, and the PIN and TOTP secret live in the environment. Protect the host, the `.env` file and the data volume.
- **What is never exposed.** No endpoint returns the access token, the PIN, the TOTP secret or a TOTP code. They are not written to logs or the request log, and error responses carry generic messages rather than exception text.
- **Static IP.** Dhan requires a whitelisted static IP for order placement APIs. v0.1 does not place orders, but if you use `dhan-token get` to place them yourself, that rule applies to you.
- Found a vulnerability? See [SECURITY.md](SECURITY.md); please do not open a public issue.

## Roadmap

v0.2 candidates: MCP server, storage plugins, OpenAPI spec, Prometheus metrics, instrument-master symbol resolution, the 10-scrips/8s option-chain limiter, websocket relay, multi-account. Details and good first issues: [docs/ROADMAP.md](docs/ROADMAP.md).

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
