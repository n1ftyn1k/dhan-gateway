# dhan-gateway-mcp

<!-- mcp-name: io.github.n1ftyn1k/dhan-gateway -->

A [Model Context Protocol](https://modelcontextprotocol.io) server for [dhan-gateway](https://github.com/n1ftyn1k/dhan-gateway), the self-hosted gateway for the DhanHQ v2 API. It gives Claude and other MCP clients read-only access to NSE/BSE index and stock option chains with Greeks, strike-by-delta, expiries, spot prices and OHLC candles for any index or F&O stock in Dhan's instrument master (NIFTY, BANKNIFTY, FINNIFTY, MIDCPNIFTY, SENSEX, BANKEX, RELIANCE, ...).

This package only installs the `dhan-gateway-mcp` command. The code lives in `dhan-gateway`, which it depends on at the same version.

> Unofficial. Not affiliated with or endorsed by Dhan / Raise Securities. Not financial advice.

## Usage

You need a running dhan-gateway and its `GATEWAY_API_KEY`. The MCP server is a thin client: it calls the gateway over HTTP, so assistants share its Dhan token, cache and rate limiter and never see a Dhan credential.

```bash
uvx dhan-gateway-mcp          # or: pip install dhan-gateway-mcp
```

| Variable | Default | Purpose |
| --- | --- | --- |
| `DHAN_GATEWAY_API_KEY` | required | The gateway's `GATEWAY_API_KEY` |
| `DHAN_GATEWAY_URL` | `http://127.0.0.1:5003` | Base URL of the gateway |
| `DHAN_GATEWAY_TIMEOUT` | `30` | Seconds to wait for the gateway |

Claude Code:

```bash
claude mcp add dhan-gateway -e DHAN_GATEWAY_API_KEY=<your GATEWAY_API_KEY> -- uvx dhan-gateway-mcp
```

Claude Desktop (`claude_desktop_config.json`):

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

## Tools

All read-only: `get_option_chain`, `find_strike_by_delta`, `get_expiry_dates`, `get_underlying_price`, `get_ohlc_daily`, `get_ohlc_intraday`, `get_ohlc_historical`, `get_past_option`, `get_market_status`, `get_market_holidays`, `get_token_status`.

Tool reference, the `streamable-http` transport and security notes: [docs/mcp.md](https://github.com/n1ftyn1k/dhan-gateway/blob/main/docs/mcp.md).

## License

[MIT](https://github.com/n1ftyn1k/dhan-gateway/blob/main/LICENSE).
