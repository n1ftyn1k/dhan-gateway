# Security Policy

dhan-gateway stores and uses broker credentials, so security reports get priority: [how to report a vulnerability](#reporting-a-vulnerability).

## Running it safely

This service holds credentials that can generate a trading session for your account. Treat it accordingly.

- **Never expose it directly to the internet.** The compose file binds to `127.0.0.1`. For remote access put it behind a reverse proxy with TLS **and** its own authentication (basic auth, mTLS, Cloudflare Access, a VPN). See [docs/deployment.md](docs/deployment.md). The API key is a second layer, not the only one: there is no brute-force throttling built in.
- **Key handling.** Generate `GATEWAY_API_KEY` and `FLASK_SECRET_KEY` randomly (the commands are in the [quickstart](README.md#quickstart)), keep them only in `.env` (mode `600`, never committed), and rotate by changing the value and restarting; that also ends all browser sessions. All clients share one key, and that key can also renew or replace the Dhan token: give it only to programs you trust.
- **Secrets at rest.** The access token is stored unencrypted in the database, and the PIN and TOTP secret live in the environment. Protect the host, the `.env` file and the data volume.
- **What is never exposed.** No endpoint returns the access token, the PIN, the TOTP secret or a TOTP code, and they are not written to logs or the request log, at any `LOG_LEVEL`. Market-data routes return generic error messages; the `/api/v1/auth/*` routes can pass on Dhan's own error text (for example "Invalid TOTP") so you can fix your setup.
- **Logs.** The access log records paths without query strings. HTTP client libraries are kept at WARNING even when `LOG_LEVEL=DEBUG`, because their debug output includes request URLs.
- **Static IP.** Dhan requires a whitelisted static IP for order placement APIs. The gateway does not place orders, but if you use `dhan-token get` to place them yourself, that rule applies to you.

## Reporting a vulnerability

Please use **GitHub private vulnerability reporting**:
<https://github.com/n1ftyn1k/dhan-gateway/security/advisories/new>
(repository → Security → Report a vulnerability).

Do **not** open a public issue, discussion or pull request for a suspected vulnerability, and do not include real tokens, PINs or TOTP secrets in a report.

Useful details: affected version, configuration (SQLite/PostgreSQL, Redis, reverse proxy), reproduction steps, and impact. You can expect an acknowledgement within 7 days. Once a fix is released, the advisory is published and reporters are credited unless they prefer otherwise.

## Supported versions

| Version | Supported |
| --- | --- |
| Latest release | Yes |
| Older | No |

Until 1.0, only the latest release receives security fixes.

## Scope

In scope:

- Authentication bypass of the gateway API key or the browser session
- Any path that exposes the Dhan access token, PIN, TOTP secret or a TOTP code (HTTP responses, logs, notifications, error messages)
- Injection, SSRF, CSRF with security impact, unsafe defaults in the shipped Docker image or compose file

Out of scope:

- Deployments that expose the gateway to the internet without a reverse proxy and additional authentication, contrary to the documentation
- Compromise of the host, the `.env` file or the database (the token is stored unencrypted by design, see [above](#running-it-safely))
- Vulnerabilities in Dhan's own API or platform: report those to Dhan
- Missing brute-force rate limiting on the API key (documented limitation; use a proxy)
