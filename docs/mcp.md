# MCP server (`dhan-gateway-mcp`)

[![dhan-gateway MCP server](https://glama.ai/mcp/servers/n1ftyn1k/dhan-gateway/badges/score.svg)](https://glama.ai/mcp/servers/n1ftyn1k/dhan-gateway)

`dhan-gateway-mcp` is a [Model Context Protocol](https://modelcontextprotocol.io) server that lets AI assistants (Claude Desktop, Claude Code and other MCP clients) read market data from your gateway: option chains with greeks, expiries, spot prices, OHLC candles and the token status.

It is a thin client, not part of the gateway process. Every tool is one authenticated `GET` against the gateway's HTTP API, so assistants share the same Dhan token, cache and rate limiter as all your other clients, and never see a Dhan credential. All tools are read-only: nothing can renew or replace the token, place an order or change gateway state.

```
MCP client (Claude)  --stdio-->  dhan-gateway-mcp  --HTTP + X-API-Key-->  dhan-gateway  -->  DhanHQ
```

The server is listed in the [official MCP Registry](https://registry.modelcontextprotocol.io) as `io.github.n1ftyn1k/dhan-gateway` and on [Glama](https://glama.ai/mcp/servers/n1ftyn1k/dhan-gateway), where you can browse its tools and quality score and try it in the [MCP Inspector](https://glama.ai/mcp/inspector).

## Prerequisites

- A running dhan-gateway that the MCP server can reach (see the [quickstart](../README.md#quickstart)), with a valid token: `curl -H "X-API-Key: $KEY" http://127.0.0.1:5003/api/v1/auth/status`.
- Its `GATEWAY_API_KEY`.
- Python 3.11+ on the machine that runs the MCP client. It does not have to be the gateway's machine; in that case reach the gateway through an SSH tunnel or your authenticating reverse proxy.

## Try it on made-up data

No Dhan account yet? You need `dhan-gateway` and `dhan-gateway-mcp` 0.5.0 or newer: older versions do not tell the assistant that the data is made up. Start a demo gateway in one terminal:

```bash
uvx --from "dhan-gateway[server]" dhan-gateway --demo
```

Then use `http://127.0.0.1:5003` as `DHAN_GATEWAY_URL` and `demo-key-for-made-up-prices-only` as `DHAN_GATEWAY_API_KEY` in the configurations below. Results with made-up data start with a `demo` note that asks the assistant to tell you so.

## Install

```bash
uvx dhan-gateway-mcp            # run without installing
pip install dhan-gateway-mcp    # or install the command
```

`dhan-gateway-mcp` is a small companion package on PyPI: it installs the command and depends on `dhan-gateway[mcp]` at the same version, where the code lives. The Flask server dependencies are not needed.

Alternative, if you already have `dhan-gateway` installed (for example in the gateway's own environment): add the extra and run the module. The extra alone does not install the `dhan-gateway-mcp` command.

```bash
pip install "dhan-gateway[mcp]"
python -m dhan_gateway.mcp_server
```

## Configuration

Environment variables only. The MCP server does not read `.env` files.

| Variable | Default | Purpose |
| --- | --- | --- |
| `DHAN_GATEWAY_API_KEY` | required | The gateway's `GATEWAY_API_KEY`. The server refuses to start without it. |
| `DHAN_GATEWAY_URL` | `http://127.0.0.1:5003` | Base URL of the gateway |
| `DHAN_GATEWAY_TIMEOUT` | `30` | Seconds to wait for the gateway. An uncached option chain can queue behind the gateway's rate limiter, so keep this well above `RATE_LIMIT_SECONDS`. `get_past_option` waits at least 180 seconds. |

| Flag | Default | Purpose |
| --- | --- | --- |
| `--transport` | `stdio` | `stdio`, or `streamable-http` to serve MCP over HTTP at `/mcp` |
| `--host` | `127.0.0.1` | Bind address for `streamable-http` |
| `--port` | `8000` | Port for `streamable-http` |

## Claude Desktop

Add the server to `claude_desktop_config.json` (Settings → Developer → Edit Config) and restart Claude Desktop:

```json
{
  "mcpServers": {
    "dhan-gateway": {
      "command": "uvx",
      "args": ["dhan-gateway-mcp"],
      "env": {
        "DHAN_GATEWAY_URL": "http://127.0.0.1:5003",
        "DHAN_GATEWAY_API_KEY": "<your GATEWAY_API_KEY>"
      }
    }
  }
}
```

Claude Desktop does not use your shell's `PATH`. If it cannot find `uvx`, use the absolute path printed by `which uvx`. With a `pip` install, set `"command"` to the absolute path of `dhan-gateway-mcp` and drop `"args"`.

## Claude Code

```bash
claude mcp add dhan-gateway \
  -e DHAN_GATEWAY_URL=http://127.0.0.1:5003 \
  -e DHAN_GATEWAY_API_KEY=<your GATEWAY_API_KEY> \
  -- uvx dhan-gateway-mcp
```

Add `--scope user` to make it available in every project. Check it with `claude mcp list`.

## Example prompts

- "Is my Dhan token valid, and when does it expire?"
- "Show the NIFTY option chain for the nearest expiry, 10 strikes either side of ATM."
- "Which BANKNIFTY expiries are available? Find the 30-delta call and the 25-delta put for the second one."
- "Compare NIFTY's daily closes for the first two weeks of December 2026."
- "Is the market open today? When is the next holiday, and does it fall before the next NIFTY expiry?"
- "How did the NIFTY 25,400 call expiring on 29 December 2026 trade in the week before? Show price, delta and volatility."
- "Get 15-minute SENSEX candles for today and summarise the session."

## Tools

Symbols are any index or F&O stock in Dhan's instrument master (`NIFTY`, `BANKNIFTY`, `FINNIFTY`, `MIDCPNIFTY`, `SENSEX`, `BANKEX`, `RELIANCE`, `HDFCBANK`, ...; the gateway's `GET /api/v1/symbols` lists them). The tools accept letters and digits only: leave out spaces and hyphens (`BAJAJAUTO`, `INDIAVIX`); symbols with `&` (`M&M`) are not reachable through the tools yet. Dates are `YYYY-MM-DD` and both ends of a range are inclusive. Each tool returns the `data` object of the matching gateway response.

| Tool | Parameters | Gateway endpoint |
| --- | --- | --- |
| `get_option_chain` | `symbol`, `expiry?`, `strikes_around_atm?` | `/api/v1/option-chain/{symbol}[/{expiry}]` |
| `find_strike_by_delta` | `symbol`, `expiry`, `target_delta`, `option_type` (`CE`/`PE`) | `/api/v1/strike-by-delta/...` |
| `get_expiry_dates` | `symbol` | `/api/v1/expiry-dates/{symbol}` |
| `get_underlying_price` | `symbol` | `/api/v1/underlying-price/{symbol}` |
| `get_ohlc_daily` | `symbol`, `from_date?`, `to_date?` (default: last 30 days) | `/api/v1/ohlc/daily/{symbol}` |
| `get_ohlc_intraday` | `symbol`, `interval` (`"1"`, `"5"`, `"15"`, `"25"`, `"60"`), `from_date?`, `to_date?` (default: today) | `/api/v1/ohlc/intraday/{symbol}` |
| `get_ohlc_historical` | `symbol`, `from_date`, `to_date`, `interval?` (`"daily"` or minutes; default `"daily"`) | `/api/v1/ohlc/historical/{symbol}/{from_date}/{to_date}` |
| `get_past_option` (0.6.0 and newer) | `symbol` (NIFTY, BANKNIFTY, FINNIFTY or SENSEX), `expiry`, `strike`, `option_type` (`CE`/`PE`), `from_date?`, `to_date?` (default: the last finished day), `interval?` (`"1"`, `"5"`, `"15"`, `"60"`; default `"15"`) | `/api/v1/past-option/{symbol}/{expiry}/{strike}/{option_type}` |
| `get_market_status` | `day?` (default: now) | `/api/v1/market/status`, or `/api/v1/market/day/{day}` |
| `get_market_holidays` | `year?` (default: the current year) | `/api/v1/market/holidays` |
| `get_token_status` | none | `/api/v1/auth/status` (never returns the token) |

Notes:

- **`strikes_around_atm`** is applied by the MCP server, not the gateway: the chain is cut to the strike nearest the underlying price plus N strikes on each side. A full chain is a hundred or more strikes with two legs each, which uses a lot of model context, so ask for a trimmed chain unless you need all of it. The gateway call and its cache entry are the same either way.
- If the gateway reports no underlying price (zero or missing), `strikes_around_atm` cannot be applied: the full chain is returned with a `note` field saying so.
- **Candles** (`data` of the three OHLC tools) are objects with `timestamp`, `open`, `high`, `low`, `close` and `volume`. `timestamp` is Unix epoch seconds exactly as Dhan sends it; convert it in `Asia/Kolkata`.
- **Intraday ranges**: `to_date` may be at most 90 days after `from_date`, which is 91 days inclusive.
- **`get_token_status`** returns the gateway's status without `client_id`, and without the recommendations that point at the gateway's write endpoints.
- **`target_delta`** is a decimal: `0.3` is "30 delta", and `30` is rejected. The sign is ignored, so `0.25` and `-0.25` with `PE` find the same put.
- There are deliberately no tools for token renewal, manual tokens, the consent flow, notifications or metrics.

## Errors

Gateway failures come back as tool errors the assistant can read and act on:

| Gateway response | Tool error |
| --- | --- |
| 401 | The API key was rejected: check `DHAN_GATEWAY_API_KEY` |
| 503 mentioning the token | The gateway has no valid DhanHQ token: renew it (`dhan-token renew` or `/auth/manual`) |
| any other 503 | The gateway is unavailable: retry shortly |
| 3xx | A redirect, which is never followed: `DHAN_GATEWAY_URL` is probably wrong or points at a proxy that wants its own login |
| 400, 404, 5xx | The status and the gateway's message, e.g. `Unknown symbol: RELIANCEE. Did you mean: RELIANCE? ...` or `DhanHQ API request failed` |
| no response | `Could not reach dhan-gateway`, with the error type only |

Error messages never contain the API key, the request URL or a redirect target.

## Security notes

- **The API key is the gateway's master key.** It is passed to the MCP server through the client's configuration file, in plain text. Protect that file like `.env`. The key is sent only in the `X-API-Key` header, only to `DHAN_GATEWAY_URL` (redirects are not followed), and is never logged or returned to the model.
- **Read-only.** Tools carry the MCP `readOnlyHint` annotation and only issue `GET` requests to the endpoints above. Annotations are hints to the client; the guarantee comes from the code, which has no write path.
- **The `streamable-http` transport has no authentication of its own.** Anyone who can reach its port can call every tool with your gateway key behind it. It binds to `127.0.0.1` by default: keep it there, and do not publish it through a reverse proxy or `--host 0.0.0.0` unless something in front of it authenticates every request. Prefer `stdio`.
- **Use `http://` only on loopback or a private tunnel.** For a remote gateway use its HTTPS URL so the key is not sent in the clear.
- **Model output is not advice.** An assistant can misread a chain or use stale data (option chains are cached for `CACHE_OPTION_CHAIN_TTL`, 60 s by default). Verify before trading.

## MCP registry and releases (maintainers)

The repository ships a [`server.json`](../server.json) for the [official MCP registry](https://github.com/modelcontextprotocol/registry), named `io.github.n1ftyn1k/dhan-gateway`. It points at the PyPI package `dhan-gateway-mcp` ([`packages/dhan-gateway-mcp`](../packages/dhan-gateway-mcp)), run with `uvx`. The registry verifies ownership by looking for the `mcp-name:` comment in that package's README as published on PyPI, for the exact version in `server.json`.

Four version strings move together and a test fails if they drift: `__version__` in `src/dhan_gateway/__init__.py`, `version` and the `dhan-gateway[mcp]==` pin in `packages/dhan-gateway-mcp/pyproject.toml`, and both `version` fields in `server.json`.

One-time setup: on PyPI, add a [pending trusted publisher](https://docs.pypi.org/trusted-publishers/creating-a-project-through-oidc/) for the project `dhan-gateway-mcp` with owner `n1ftyn1k`, repository `dhan-gateway`, workflow `release.yml` and environment `release`.

Each release:

1. In the README, remove "from x.y" remarks that this release makes true. In `docs/`, turn "newer than x.y" into the number of this release.
2. Bump the four version strings and push the `vX.Y.Z` tag. `release.yml` publishes `dhan-gateway`, then `dhan-gateway-mcp`.
3. Once both are on PyPI, publish the manifest from the repository root with the registry's [`mcp-publisher`](https://github.com/modelcontextprotocol/registry) CLI:

   ```bash
   mcp-publisher login github
   mcp-publisher publish
   ```
