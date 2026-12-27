# dhan-gateway

[![CI](https://github.com/n1ftyn1k/dhan-gateway/actions/workflows/ci.yml/badge.svg)](https://github.com/n1ftyn1k/dhan-gateway/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/dhan-gateway)](https://pypi.org/project/dhan-gateway/)
[![Python versions](https://img.shields.io/pypi/pyversions/dhan-gateway)](https://pypi.org/project/dhan-gateway/)
[![License: MIT](https://img.shields.io/github/license/n1ftyn1k/dhan-gateway)](https://github.com/n1ftyn1k/dhan-gateway/blob/main/LICENSE)

**One Dhan login for all your trading scripts.** dhan-gateway is a small self-hosted server that renews your DhanHQ access token every day and gives your bots, notebooks, dashboards and AI assistants NSE and BSE option chains with Greeks, strike-by-delta and candles over a simple REST API. NIFTY, BANKNIFTY, FINNIFTY, SENSEX and every F&O stock.

[Try the demo](#try-it-without-a-dhan-account) · [Quickstart](#quickstart) · [Past option prices](#past-prices-of-one-option-contract) · [API](https://github.com/n1ftyn1k/dhan-gateway/blob/main/docs/api.md) · [Claude / MCP](https://github.com/n1ftyn1k/dhan-gateway/blob/main/docs/mcp.md) · [All docs](#documentation)

![Without a gateway, each script logs in to Dhan by itself and its new token ends the other scripts' sessions. With dhan-gateway, all of them share one token, one cache and one rate limiter.](https://raw.githubusercontent.com/n1ftyn1k/dhan-gateway/main/docs/images/overview.svg)

Dhan allows one active token per account, and it expires after 24 hours. The option chain allows one request every 3 seconds for all your programs together. With the gateway, ten programs watching the NIFTY chain cost Dhan one request a minute, and none of them sees your PIN. If a renewal fails, it can alert you by email, Telegram or webhook, once you [set one up](https://github.com/n1ftyn1k/dhan-gateway/blob/main/docs/configuration.md).

> Unofficial. Not affiliated with or endorsed by Dhan / Raise Securities. Not financial advice. Use at your own risk; you are responsible for compliance with Dhan's terms and SEBI rules.

## What you can ask it

| You want | Ask |
| --- | --- |
| The option chain with Greeks | `/api/v1/option-chain/NIFTY` |
| Its expiry dates | `/api/v1/expiry-dates/NIFTY` |
| The 30-delta call of an expiry | `/api/v1/strike-by-delta/NIFTY/<expiry>/0.3/CE` |
| Daily candles of an index or F&O stock | `/api/v1/ohlc/daily/NIFTY` |
| Candles of 1 to 60 minutes | `/api/v1/ohlc/intraday/NIFTY?interval=15` |
| Whether the market is open, and the next trading day | `/api/v1/market/status` |
| [Past candles with Greeks](#past-prices-of-one-option-contract) of one index option contract | `/api/v1/past-option/NIFTY/<expiry>/<strike>/CE?from_date=...&to_date=...` |

Also spot prices, symbol search and Prometheus metrics: [all endpoints](https://github.com/n1ftyn1k/dhan-gateway/blob/main/docs/api.md). It cannot place orders.

## Past prices of one option contract

What did the NIFTY 25,400 call of 29 December cost a week earlier? Dhan's expired options API cannot be asked that way: it goes by distance from the market, so the strike behind it keeps changing, and Dhan documents a limit of [one day per request](https://github.com/n1ftyn1k/dhan-gateway/blob/main/docs/dh-905-expired-options.md). The gateway follows the contract you name, up to 14 calendar days per request.

Start the [demo](#try-it-without-a-dhan-account) or [your own gateway](#quickstart) and set `DHAN_GATEWAY_API_KEY`, then:

```python
from dhan_gateway.client import GatewayClient  # pip install dhan-gateway

strike = 25400  # in the demo: 10000
with GatewayClient() as gateway:
    past = gateway.past_option("NIFTY", "2026-12-29", strike, "CE",
                               from_date="2026-12-21", to_date="2026-12-24", interval=15)

print(past["data"][0])  # the first candle, with open interest, index price, volatility and Greeks
print(past["gaps"])     # the periods without data, each with the reason
```

It covers NIFTY, BANKNIFTY and FINNIFTY since 2022 and SENSEX since May 2023. How much Dhan has depends on the strike, expiry and date, and the gateway never fills in a missing price, so check `gaps` before you trust a backtest: [coverage and accuracy](https://github.com/n1ftyn1k/dhan-gateway/blob/main/docs/past-options.md).

## Try it without a Dhan account

Demo mode runs the real gateway on made-up prices:

```bash
docker run --rm -p 127.0.0.1:5003:5003 ghcr.io/n1ftyn1k/dhan-gateway dhan-gateway --demo
# or without Docker (Linux, macOS, WSL)
uvx --from "dhan-gateway[server]" dhan-gateway --demo
```

In a second terminal:

```bash
export DHAN_GATEWAY_API_KEY=demo-key-for-made-up-prices-only
curl -H "X-API-Key: $DHAN_GATEWAY_API_KEY" http://127.0.0.1:5003/api/v1/option-chain/NIFTY
```

The answer has a call and a put for every strike in `data.option_chain`. One of them, shortened:

```json
{"strikePrice": 9800.0,
 "ce": {"lastPrice": 70.05, "delta": 0.53156, "theta": -7.80789, "openInterest": 2117550},
 "pe": {"lastPrice": 58.65, "delta": -0.46844, "theta": -5.12664, "openInterest": 2882600}}
```

The demo knows NIFTY, BANKNIFTY, FINNIFTY and SENSEX, with NIFTY near 10,000: never trade or backtest on it. To click through the API, open <http://127.0.0.1:5003/docs>, sign in with the same key, and enter it once more under **Authorize**. Stop the demo with Ctrl+C before you start the real gateway.

## Quickstart

You need:

- Docker
- your Dhan client ID and PIN, and [TOTP enabled on your Dhan account](https://github.com/n1ftyn1k/dhan-gateway/blob/main/docs/totp-setup.md)
- Dhan's [Data API plan](https://docs.dhanhq.co/pricing) (₹499 a month plus tax in December 2026): Dhan's option chain and candles need it. The gateway itself is free.

The gateway holds credentials that can open a trading session. Run it on a machine you control, and only one per Dhan account.

```bash
git clone https://github.com/n1ftyn1k/dhan-gateway.git && cd dhan-gateway
cp .env.example .env && chmod 600 .env

# Two secrets for .env
python3 -c "import secrets; print('GATEWAY_API_KEY=' + secrets.token_urlsafe(32))"
python3 -c "import secrets; print('FLASK_SECRET_KEY=' + secrets.token_hex(32))"
$EDITOR .env    # those two, plus DHANHQ_CLIENT_ID, DHANHQ_PIN and DHANHQ_TOTP_SECRET

docker compose up -d
```

It fetches its first token within seconds and a new one every morning at 07:15 IST:

```bash
export DHAN_GATEWAY_API_KEY='your GATEWAY_API_KEY'
curl -H "X-API-Key: $DHAN_GATEWAY_API_KEY" http://127.0.0.1:5003/api/v1/auth/status
curl -H "X-API-Key: $DHAN_GATEWAY_API_KEY" http://127.0.0.1:5003/api/v1/option-chain/NIFTY
```

Without Docker (Linux, macOS, WSL), run `pip install "dhan-gateway[server]"`, then `dhan-gateway` in the folder with your `.env` (made from [`.env.example`](https://github.com/n1ftyn1k/dhan-gateway/blob/main/.env.example)).

It listens on your own machine only. The API key also controls token renewal, so give it only to programs you trust, and [read this before you open the gateway to a network](https://github.com/n1ftyn1k/dhan-gateway/blob/main/SECURITY.md#running-it-safely).

## Ask Claude

```bash
claude mcp add dhan-gateway -e DHAN_GATEWAY_API_KEY="$DHAN_GATEWAY_API_KEY" -- uvx dhan-gateway-mcp
```

Then ask, for example:

- "Which NIFTY strikes have the most open interest for the next expiry?"
- "Find the 20-delta strangle for the next BANKNIFTY expiry."

The tools only read. They work with the demo and with other MCP clients too: [setup and tools](https://github.com/n1ftyn1k/dhan-gateway/blob/main/docs/mcp.md).

## Python

```python
from dhan_gateway.client import GatewayClient  # pip install dhan-gateway

with GatewayClient() as gateway:  # reads DHAN_GATEWAY_URL and DHAN_GATEWAY_API_KEY
    expiry = gateway.expiry_dates("NIFTY")["expiry_dates"][0]
    strike = gateway.strike_by_delta("NIFTY", expiry, 0.3, "CE")["strike_price"]
```

## When not to use it

- You have a single Python script: use Dhan's official [`dhanhq`](https://github.com/dhan-oss/DhanHQ-py) package.
- You need orders, positions or live ticks: the gateway has none of them. It can still [keep the token](https://github.com/n1ftyn1k/dhan-gateway/blob/main/docs/python.md#the-dhan-token-cli) for the code that does.
- You need prices fresher than the cache, 60 seconds for the option chain by default.
- You cannot run it on a private machine that you control.

## Documentation

| Page | What it covers |
| --- | --- |
| [API](https://github.com/n1ftyn1k/dhan-gateway/blob/main/docs/api.md) | Every endpoint, symbols, market calendar, errors, OpenAPI |
| [Past option candles](https://github.com/n1ftyn1k/dhan-gateway/blob/main/docs/past-options.md) | What is covered, gaps, how exact it is |
| [DH-905 on Dhan's expired options API](https://github.com/n1ftyn1k/dhan-gateway/blob/main/docs/dh-905-expired-options.md) | Why Dhan refuses the request, and a script that works without the gateway |
| [Python client and `dhan-token`](https://github.com/n1ftyn1k/dhan-gateway/blob/main/docs/python.md) | Typed client, and the token for your own code |
| [Claude and other MCP clients](https://github.com/n1ftyn1k/dhan-gateway/blob/main/docs/mcp.md) | Setup and tool reference |
| [Configuration](https://github.com/n1ftyn1k/dhan-gateway/blob/main/docs/configuration.md) | Every setting, how renewal works, limitations |
| [Deployment](https://github.com/n1ftyn1k/dhan-gateway/blob/main/docs/deployment.md) | Docker, systemd, reverse proxy, demo mode |
| [Monitoring](https://github.com/n1ftyn1k/dhan-gateway/blob/main/docs/monitoring.md) | Prometheus metrics and alerts |
| [Security](https://github.com/n1ftyn1k/dhan-gateway/blob/main/SECURITY.md) | Running it safely, reporting a vulnerability |

## Contributing

Issues and pull requests are welcome. The tests run offline and need no Dhan account: [how to start](https://github.com/n1ftyn1k/dhan-gateway/blob/main/CONTRIBUTING.md), [good first issues](https://github.com/n1ftyn1k/dhan-gateway/labels/good%20first%20issue), [roadmap](https://github.com/n1ftyn1k/dhan-gateway/blob/main/docs/ROADMAP.md).

[MIT license](https://github.com/n1ftyn1k/dhan-gateway/blob/main/LICENSE)
