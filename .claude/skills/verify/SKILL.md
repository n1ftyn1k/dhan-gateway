---
name: verify
description: Check a change to dhan-gateway by running the real server with throwaway settings and probing it. Use before committing any change to what the server, CLI or MCP server does. Not for docs alone.
---

No Dhan account is needed. Never use real credentials here.

1. Set up once: `python -m venv .venv && .venv/bin/pip install -e ".[server,dev]"`
2. `.venv/bin/ruff check .` and `.venv/bin/python -m pytest -q`
3. Start the server on a spare port with a throwaway database:

   ```bash
   T=$(mktemp -d); KEY=$(openssl rand -hex 32)
   env -i PATH="$PATH" HOME="$T" DHANHQ_CLIENT_ID=1 AUTO_RENEWAL_ENABLED=false \
     GATEWAY_API_KEY=$KEY FLASK_SECRET_KEY=$(openssl rand -hex 32) \
     DATABASE_URL=sqlite:///$T/gw.db SERVICE_HOST=127.0.0.1 SERVICE_PORT=5903 \
     .venv/bin/dhan-gateway > "$T/log" 2>&1 &
   ```

   To check routes with data, run `SERVICE_PORT=5903 .venv/bin/dhan-gateway --demo` instead: made-up prices, no
   settings needed, key `demo-key-for-made-up-prices-only`. Step 4's 503 is then a 200 with `"demo": true`.

4. Probe what you changed, and always these:

   | Request | Expect |
   |---|---|
   | `/liveness`, `/health`, `/ready` | 200 without a key |
   | `/openapi.json`, `/api/v1/symbols`, `/api/v1/market/status` | 401 without a key, 200 with `X-API-Key: $KEY` |
   | `/api/v1/option-chain/NIFTY` | 401 without a key, 503 "No valid DhanHQ access token" with it |

5. Try to break it: an unknown symbol, a malformed date, a wrong key, the same request twice.
6. `grep -c "$KEY" "$T/log"` must print 0 (not in a demo: its banner shows the public key). Then stop the server you started.

A new or changed route also needs its entry in `openapi.py`, `docs/api.md` and `CHANGELOG.md`.
Say what you ran and what it showed. If it didn't start, give the error.
