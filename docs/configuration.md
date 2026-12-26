# Configuration

All configuration is environment variables; `.env` in the working directory is loaded automatically. [`.env.example`](../.env.example) documents every option.

| Variable | Default | Purpose |
| --- | --- | --- |
| `DHANHQ_CLIENT_ID` | required | Your Dhan client ID |
| `GATEWAY_API_KEY` | required | Key clients must send to the gateway (at least 32 characters) |
| `FLASK_SECRET_KEY` | required | Signs the browser session cookie |
| `DHANHQ_TOTP_SECRET` | | Base32 TOTP secret ([setup](totp-setup.md)) |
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
| `MARKET_EXTRA_HOLIDAYS` | empty | Holidays announced after this release: comma-separated `YYYY-MM-DD` dates ([details](api.md#changes-after-a-release)) |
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

## Cache and rate limits

Answers are cached in Redis, or in the process if `REDIS_URL` is not set. Requests that arrive together for the same uncached chain share one call to Dhan. Every call to Dhan waits for a rate limiter of its category (option chain, data, quote), so candles are not held back by the option chain's 3 seconds. Ten programs polling the NIFTY option chain cost one request to Dhan per `CACHE_OPTION_CHAIN_TTL`.

## How renewal works

With auto-renewal on, the gateway calls Dhan's `generateAccessToken` once a day at `AUTO_RENEWAL_TIME`. Transient failures (timeouts, "Invalid TOTP", Dhan's 2-minute limit) are retried up to `AUTO_RENEWAL_MAX_ATTEMPTS` times, then once more `AUTO_RENEWAL_LATE_RETRY_MINUTES` later. Other errors, such as a wrong PIN, are not retried. On startup it runs a catch-up if there is no valid token or there has been no successful renewal today after the scheduled time. You get a notification on success or failure, plus a daily reminder while the token is expired.

**Run exactly one gateway process.** The scheduler lives inside the server process. `dhan-gateway` (and the Docker image) start gunicorn with one worker and several threads. If you launch gunicorn yourself with `--workers 2`, two schedulers will both try to renew, and the second attempt hits Dhan's 2-minute limit. Scale with threads (`GUNICORN_THREADS`), not workers or replicas.

## Limitations

- **No brute-force throttling.** Wrong API keys and failed `/auth/login` attempts are not rate-limited or locked out. Use a long random key (32+ characters is enforced) and keep the gateway behind a proxy or private network.
- **Single account, single key.** One Dhan account per gateway and one shared API key for all clients; no per-client keys, scopes or audit trail.
- **Single process.** No horizontal scaling; the in-process cache and rate limiter are per process.
- **Token expiry source.** Expiry is read from the token's JWT `exp` claim. If that is ever unreadable the gateway falls back to Dhan's `expiryTime` field, which carries no UTC offset; it is interpreted as Indian time, which is inferred from Dhan's examples and not confirmed by their documentation.
- **Rate-limit state is in memory.** The `RATE_LIMIT_*` settings default to Dhan's documented limits, with 0.1 s of headroom on the option-chain interval (`0` turns one off), and are enforced per process: the daily data-API count restarts from zero when the gateway restarts, and calls made to Dhan outside the gateway are not counted. Dhan does not document when its daily count resets; the gateway assumes midnight in `TIMEZONE`. The option-chain interval applies to the whole bucket (chains and expiry lists for all symbols), which is stricter than Dhan requires.
- **Underlying price freshness.** `/underlying-price` is taken from the cached option chain, so it can lag by up to `CACHE_OPTION_CHAIN_TTL`.
- **Symbols.** Indices and F&O stocks only: no commodities (MCX), currencies, or stocks without options. Stocks resolve to their NSE listing. On a first start with no cached list, requests wait up to 15 seconds for the download and then use the four built-in indices until it finishes.
- Read-only market data, token stored unencrypted (see [Running it safely](../SECURITY.md#running-it-safely)).
