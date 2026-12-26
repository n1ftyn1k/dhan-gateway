# Contributing to dhan-gateway

Thanks for helping. Bug reports, docs fixes, example clients and code are all welcome. For anything bigger than a small fix, open an issue first so we can agree on the approach. The [roadmap](docs/ROADMAP.md) has a list of good first issues.

By participating you agree to the [Code of Conduct](CODE_OF_CONDUCT.md).

## Development setup

Requires Python 3.11+.

```bash
git clone https://github.com/n1ftyn1k/dhan-gateway.git
cd dhan-gateway
python -m venv .venv && . .venv/bin/activate
pip install -e ".[server,dev]"
```

## Tests and lint

```bash
ruff check .
pytest -q
```

Both must pass; CI runs them on Python 3.11 to 3.15.

- **Tests run offline.** Never call Dhan (or any network service) from a test. Patch `requests`, `smtplib` or `dhanhq_client._make_request`. `tests/conftest.py` points the store at a throwaway SQLite file and disables Redis.
- New behaviour needs a test. Bug fixes should come with a test that fails without the fix.
- You do not need a Dhan account to work on most of the codebase.

To run the server locally:

```bash
cp .env.example .env    # set DHANHQ_CLIENT_ID, GATEWAY_API_KEY, FLASK_SECRET_KEY
dhan-gateway
```

Docker: `docker build -t dhan-gateway:dev .`

## Project layout

```
src/dhan_gateway/
  config.py          environment-driven settings, startup validation
  security.py        API key / session enforcement
  token_manager.py   token generation (TOTP), consent flow, renewal with retry
  scheduler.py       daily renewal + reminder jobs (single process only)
  dhanhq_client.py   upstream HTTP client, rate limiter, response mapping
  cache_manager.py   Redis or in-process cache
  database.py        SQLAlchemy models (SQLite + PostgreSQL)
  notifier.py        SMTP / webhook / Telegram
  cli.py             dhan-token
  mcp_server.py      MCP tools over the gateway's HTTP API (never imports the app)
  routes/            Flask blueprints
packages/dhan-gateway-mcp/   companion distribution: the `dhan-gateway-mcp` command, no code
```

## Ground rules

- **Secrets never leave the process.** No endpoint, log line, error message, notification or test fixture may contain an access token, PIN, TOTP secret or TOTP code. Exceptions from `requests` include the request URL (which can carry credentials): log `type(e).__name__`, not `str(e)`.
- New routes are protected by the API key automatically. Do not add paths to `OPEN_PATHS` in `security.py` without discussion.
- Keep it small: minimal dependencies, no speculative abstractions, match the surrounding style.
- Must work on both SQLite and PostgreSQL: no dialect-specific SQL.
- Update the page in `docs/` (the README only when it changes what a newcomer sees), `.env.example` and `CHANGELOG.md` when behaviour or configuration changes.

## Commits and pull requests

- [Conventional Commits](https://www.conventionalcommits.org/): `feat:`, `fix:`, `docs:`, `refactor:`, `test:`, `chore:`, `ci:`. Small, focused commits.
- One logical change per pull request; fill in the PR template.
- No DCO sign-off or CLA is required. Contributions are licensed under the project's [MIT license](LICENSE).

## Security issues

Do not open public issues for vulnerabilities. See [SECURITY.md](SECURITY.md).
