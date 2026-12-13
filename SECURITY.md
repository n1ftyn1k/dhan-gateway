# Security Policy

dhan-gateway stores and uses broker credentials, so security reports get priority.

## Reporting a vulnerability

Please use **GitHub private vulnerability reporting**:
<https://github.com/n1ftyn1k/dhan-gateway/security/advisories/new>
(repository → Security → Report a vulnerability).

Do **not** open a public issue, discussion or pull request for a suspected vulnerability, and do not include real tokens, PINs or TOTP secrets in a report.

Useful details: affected version, configuration (SQLite/PostgreSQL, Redis, reverse proxy), reproduction steps, and impact. You can expect an acknowledgement within 7 days. Once a fix is released, the advisory is published and reporters are credited unless they prefer otherwise.

## Supported versions

| Version | Supported |
| --- | --- |
| 0.1.x | Yes |
| < 0.1 | No |

Until 1.0, only the latest minor release receives security fixes.

## Scope

In scope:

- Authentication bypass of the gateway API key or the browser session
- Any path that exposes the Dhan access token, PIN, TOTP secret or a TOTP code (HTTP responses, logs, notifications, error messages)
- Injection, SSRF, CSRF with security impact, unsafe defaults in the shipped Docker image or compose file

Out of scope:

- Deployments that expose the gateway to the internet without a reverse proxy and additional authentication, contrary to the documentation
- Compromise of the host, the `.env` file or the database (the token is stored unencrypted by design in 0.1; see the README security notes)
- Vulnerabilities in Dhan's own API or platform: report those to Dhan
- Missing brute-force rate limiting on the API key (documented limitation; use a proxy)
