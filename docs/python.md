# Python client and command line

## Python client

`pip install dhan-gateway` (without `[server]`) includes a typed client for the read endpoints. It needs only the core install, not the server extra.

```python
from dhan_gateway.client import GatewayClient

with GatewayClient() as gateway:  # reads DHAN_GATEWAY_URL (default http://127.0.0.1:5003) and DHAN_GATEWAY_API_KEY
    expiry = gateway.expiry_dates("NIFTY")["expiry_dates"][0]
    strike = gateway.strike_by_delta("NIFTY", expiry, 0.3, "CE")["strike_price"]
```

Methods: `option_chain`, `strike_by_delta`, `expiry_dates`, `underlying_price`, `ohlc_daily`, `ohlc_intraday`, `ohlc_historical`, `past_option`, `token_status`, `symbols`, `market_status`, `market_day`, `market_holidays` and `health`. Each returns the `data` object of the response, except `health()`, which returns the full `/health` body (also when it reports `unhealthy`); dates can be `datetime.date` or `YYYY-MM-DD` strings. Errors are subclasses of `GatewayError`: `BadRequestError` (400), `AuthenticationError` (401), `NotFoundError` (404), `RateLimitedError` (429, with `retry_after` in seconds), `NoTokenError` (503, no valid Dhan token) and `GatewayUnavailableError` (other 5xx, redirects, connection failures). `symbols()` needs a gateway newer than 0.1.0 and raises `NotFoundError` on older ones; the three `market_` methods need one newer than 0.3.0, `past_option()` needs 0.6.0 or newer.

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
