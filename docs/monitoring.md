# Monitoring with Prometheus

`GET /metrics/prometheus` serves the gateway's metrics in the Prometheus text format. Like every other API route it needs the gateway key, which Prometheus sends as a bearer token. (`GET /metrics` is the older JSON view and is unchanged.)

## Scrape configuration

Put the value of `GATEWAY_API_KEY` in a file only Prometheus can read, then:

```yaml
scrape_configs:
  - job_name: dhan-gateway
    metrics_path: /metrics/prometheus
    authorization:
      credentials_file: /etc/prometheus/dhan-gateway.key
    static_configs:
      - targets: ["127.0.0.1:5003"]
```

A scrape reads the token state from the gateway's database and never calls Dhan.

The gateway key opens the whole API, so treat the Prometheus host as a trusted client. If the gateway sits behind a proxy with basic auth, scrape it directly on the private network: both use the `Authorization` header.

## Metrics

| Metric | Type | Labels | Meaning |
| --- | --- | --- | --- |
| `dhan_gateway_token_valid` | gauge | | 1 if there is an access token that has not expired, otherwise 0 (also when the database cannot be read). A token Dhan has revoked still counts as valid here; it shows up as `status="401"` below. |
| `dhan_gateway_token_expiry_timestamp_seconds` | gauge | | Unix time at which the token expires. Absent without a valid token. |
| `dhan_gateway_token_renewals_total` | counter | `outcome` | Attempts to generate a token via TOTP + PIN. `outcome` is `success`, `retryable_failure` (a timeout, a rejected TOTP code, Dhan's 2-minute limit) or `terminal_failure` (a wrong PIN, missing credentials: needs you). |
| `dhan_gateway_token_last_renewal_timestamp_seconds` | gauge | `outcome` | Unix time of the last attempt with this outcome since the gateway started, 0 if there was none. |
| `dhan_gateway_upstream_requests_total` | counter | `endpoint`, `status` | HTTP requests to Dhan, retries included. `status` is the HTTP status, `timeout`, or `error` when there was no response. |
| `dhan_gateway_upstream_request_duration_seconds` | histogram | `endpoint` | Duration of those requests, without time spent waiting for the rate limiter. |
| `dhan_gateway_cache_lookups_total` | counter | `type`, `result` | Cache lookups. `type` is `option_chain`, `expiry_dates`, `ohlc`, `past_option` (one lookup per day and position) or `underlying_price`; `result` is `hit` or `miss`. One request can do several lookups. |
| `dhan_gateway_rate_limit_requests_total` | counter | `bucket` | Requests let through by the rate limiter. `bucket` is `option_chain`, `data`, `quote` or `other`. |
| `dhan_gateway_rate_limit_waits_total` | counter | `bucket` | Requests the rate limiter delayed. |
| `dhan_gateway_rate_limit_wait_seconds_total` | counter | `bucket` | Time requests spent waiting. |
| `dhan_gateway_rate_limit_rejections_total` | counter | `bucket` | Requests refused because the daily cap was used up. |
| `dhan_gateway_rate_limit_daily_requests` | gauge | `bucket` | Requests counted against the daily cap today. |
| `dhan_gateway_rate_limit_daily_limit` | gauge | `bucket` | The daily cap. Only for buckets that have one. |

The standard `process_*` and `python_*` metrics are included as well.

Good to know:

- Counters start from zero when the gateway restarts. `rate()` and `increase()` allow for that, but miss what happens between the restart and the next scrape.
- Renewals made with the `dhan-token` CLI run in their own process, so they are not in the renewal metrics. `dhan_gateway_token_valid` and the expiry do reflect them.
- A 200 from `/app/generateAccessToken` is not a successful renewal: Dhan also answers 200 when it rejects a TOTP code. Use `dhan_gateway_token_renewals_total`.
- The daily download of the instrument list is a public file, not an API call, and is not counted.
- The ratio queries below return `NaN` when there was no traffic in the window.

## Useful queries

```promql
# Hours until the token expires
(dhan_gateway_token_expiry_timestamp_seconds - time()) / 3600

# Cache hit ratio, per kind of data
sum by (type) (rate(dhan_gateway_cache_lookups_total{result="hit"}[5m]))
  / sum by (type) (rate(dhan_gateway_cache_lookups_total[5m]))

# Average rate-limiter wait per request, per bucket
rate(dhan_gateway_rate_limit_wait_seconds_total[5m]) / rate(dhan_gateway_rate_limit_requests_total[5m])

# 95th percentile of Dhan's response time, per endpoint
histogram_quantile(0.95, sum by (endpoint, le) (rate(dhan_gateway_upstream_request_duration_seconds_bucket[5m])))
```

## Alerts

Do not alert on a token that expires soon. Tokens last 24 hours and are renewed once a day, so every token is close to expiry just before a normal renewal. Alert on a missing token and on renewals that fail:

```yaml
groups:
  - name: dhan-gateway
    rules:
      - alert: DhanGatewayDown
        expr: up{job="dhan-gateway"} == 0
        for: 5m
      - alert: DhanTokenInvalid
        expr: dhan_gateway_token_valid == 0
        for: 5m
      - alert: DhanTokenRenewalFailing
        # The last attempt failed. Clears when a renewal succeeds (or the gateway restarts)
        expr: >-
          max by (instance) (dhan_gateway_token_last_renewal_timestamp_seconds{outcome!="success"})
          > max by (instance) (dhan_gateway_token_last_renewal_timestamp_seconds{outcome="success"})
        for: 10m
      - alert: DhanRejectsToken
        # Market data only: /profile also checks tokens pasted by hand
        expr: sum by (instance) (rate(dhan_gateway_upstream_requests_total{status="401", endpoint=~"/(optionchain|charts).*"}[10m])) > 0
      - alert: DhanDailyCapNearlyUsed
        expr: dhan_gateway_rate_limit_daily_requests / dhan_gateway_rate_limit_daily_limit > 0.9
```
