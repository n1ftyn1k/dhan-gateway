# Deployment

dhan-gateway is one small process plus a data directory. Three rules apply to every deployment:

1. **One process.** The token-renewal scheduler runs inside the server. Run a single container / a single gunicorn worker (the default). Never set `--workers` above 1 and never run two replicas against the same Dhan account: each would renew the token and invalidate the other's.
2. **Loopback by default.** Bind to `127.0.0.1` and put an authenticating reverse proxy in front if anything outside the host needs access.
3. **Persist `data/`.** With the default SQLite store, the token lives in `./data/dhan_gateway.db`. Losing it is harmless (a new token is generated at startup when TOTP is configured) but the request log goes with it.

## Docker Compose (recommended)

```bash
cp .env.example .env && chmod 600 .env    # fill it in
docker compose up -d
docker compose logs -f gateway
```

The provided `docker-compose.yml` publishes `127.0.0.1:5003`, stores SQLite in the named volume `gateway-data`, runs as a non-root user and has a container healthcheck (`/liveness`).

- **Ports:** inside the container the server always listens on `0.0.0.0:5003`; compose pins this, so `SERVICE_HOST` / `SERVICE_PORT` in `.env` have no effect under compose. To publish a different host port set `GATEWAY_HOST_PORT=8080` in `.env`.
- **Building from source:** `docker compose up -d --build` builds the image locally instead of pulling it from GHCR.

- **Redis cache:** set `REDIS_URL=redis://redis:6379/0` in `.env`, then `docker compose --profile redis up -d`. Without it the cache is in-process, which is fine for a single instance; it simply starts empty after a restart.
- **PostgreSQL:** set `DATABASE_URL=postgresql://user:password@host:5432/db`. Tables are created automatically on startup. The image already contains the driver.
- **Upgrades:** `docker compose pull && docker compose up -d`. Pin a version tag (`ghcr.io/n1ftyn1k/dhan-gateway:0.1`) instead of `latest` if you want upgrades to be deliberate.

## Reverse proxy

Only needed if clients are not on the same host. The proxy must terminate TLS and should add its own authentication layer; the gateway API key is then your second factor. Set in `.env`:

```dotenv
SERVICE_PUBLIC_URL=https://dhan.example.com
```

With an `https://` public URL the session cookie is marked `Secure` automatically (`SESSION_COOKIE_SECURE` overrides this).

### Caddy with basic auth

```caddyfile
dhan.example.com {
	# Generate the hash with: caddy hash-password
	basic_auth {
		trader <bcrypt-hash-from-caddy-hash-password>
	}

	reverse_proxy 127.0.0.1:5003
}
```

(`basic_auth` is the directive name since Caddy 2.8; older versions call it `basicauth`.)

Basic auth occupies the `Authorization` header, so behind this proxy clients must send the gateway key as **`X-API-Key`**, not as a Bearer token:

```bash
curl -u trader:password -H "X-API-Key: $KEY" https://dhan.example.com/api/v1/auth/status
```

The same applies to "Try it out" on `/docs`: under **Authorize**, fill in `ApiKeyHeader`, not `BearerToken`.

If your API clients are all on the host or a private network and only the token page needs remote access, protect and expose just that (`/docs` is then not reachable from outside):

```caddyfile
dhan.example.com {
	@ui path /auth/*
	handle @ui {
		basic_auth {
			trader <bcrypt-hash-from-caddy-hash-password>
		}
		reverse_proxy 127.0.0.1:5003
	}
	respond 404
}
```

### Cloudflare Access (or any identity-aware proxy)

Put the hostname behind a Cloudflare Access application (or Tailscale, Pomerium, oauth2-proxy, ...) so that people authenticate with your identity provider before a request reaches the gateway. For non-interactive clients use the proxy's machine credentials (Cloudflare calls them service tokens) in addition to `X-API-Key`. Keep the origin itself bound to loopback or a private network so the proxy cannot be bypassed.

If you use the API key & secret browser flow, the redirect URL registered on Dhan must be `<SERVICE_PUBLIC_URL>/auth/callback`, and that path must be reachable in *your* browser through the proxy.

### VPN / private network

For personal use the simplest safe remote setup is no public hostname at all: keep the gateway on loopback or a WireGuard/Tailscale interface and reach it over the VPN.

## systemd (without Docker)

```bash
sudo useradd --system --home /opt/dhan-gateway --create-home dhan-gateway
sudo -u dhan-gateway python3 -m venv /opt/dhan-gateway/venv
sudo -u dhan-gateway /opt/dhan-gateway/venv/bin/pip install "dhan-gateway[server]"
sudo install -o dhan-gateway -g dhan-gateway -m 600 .env /opt/dhan-gateway/.env
```

`/etc/systemd/system/dhan-gateway.service`:

```ini
[Unit]
Description=dhan-gateway
After=network-online.target
Wants=network-online.target

[Service]
User=dhan-gateway
Group=dhan-gateway
WorkingDirectory=/opt/dhan-gateway
EnvironmentFile=/opt/dhan-gateway/.env
ExecStart=/opt/dhan-gateway/venv/bin/dhan-gateway
Restart=on-failure
RestartSec=5

NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=true
ReadWritePaths=/opt/dhan-gateway

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now dhan-gateway
journalctl -u dhan-gateway -f
```

`dhan-gateway` binds `127.0.0.1:5003` unless you set `SERVICE_HOST`. SQLite data goes to `/opt/dhan-gateway/data/`. Use the CLI with the same environment:

```bash
cd /opt/dhan-gateway && sudo -u dhan-gateway venv/bin/dhan-token status
```

Note: systemd's `EnvironmentFile` does not strip inline comments; keep comments on their own lines, as in `.env.example`.

## Demo mode

`dhan-gateway --demo` (0.5.0 and newer) runs the real gateway on made-up prices: no Dhan account, no `.env`, and nothing is sent to Dhan. The API key is `demo-key-for-made-up-prices-only`.

The demo knows NIFTY, BANKNIFTY, FINNIFTY and SENSEX. Prices are deliberately far from the real ones (NIFTY is near 10,000), move during market hours, and every response with made-up data carries `"demo": true`. Do not use them for trading or backtesting. Token renewal is switched off. A demo ignores the credentials, database and notification settings of a real installation, and no setting can turn a real gateway into a demo.

To see what the cache saves, request the same option chain ten times and ask the gateway how many requests would have gone to Dhan:

```bash
export KEY=demo-key-for-made-up-prices-only

for i in $(seq 10); do curl -s -o /dev/null -H "X-API-Key: $KEY" http://127.0.0.1:5003/api/v1/option-chain/NIFTY; done
curl -s -H "X-API-Key: $KEY" http://127.0.0.1:5003/metrics/prometheus | grep 'requests_total{endpoint="/optionchain",status="200"}'
# dhan_gateway_upstream_requests_total{endpoint="/optionchain",status="200"} 1.0
```

## Operations

| Task | How |
| --- | --- |
| Is it healthy? | `GET /health` (no key). `GET /metrics` with the key for cache/db/token detail. Prometheus and alerts: [monitoring.md](monitoring.md). |
| Is the token valid? | `dhan-token status` or `GET /api/v1/auth/status` |
| Force a new token | `dhan-token renew` or `POST /api/v1/auth/test-renewal` |
| Test notifications | `POST /api/v1/auth/test-notification` |
| Rotate the gateway key | Change `GATEWAY_API_KEY`, restart, update clients |
| Host clock | Keep NTP running: TOTP codes depend on it |
| Backups | Nothing irreplaceable is stored; back up `.env` securely |
