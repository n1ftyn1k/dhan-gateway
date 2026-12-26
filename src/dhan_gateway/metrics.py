"""
Prometheus metrics, served at /metrics/prometheus.

Counters live in this process: they start from zero on a restart, and token
renewals made by the `dhan-token` CLI (its own process) are not in them.
Token state and rate-limiter figures are read when Prometheus scrapes.
"""

import time
from contextlib import contextmanager
from datetime import datetime
from types import SimpleNamespace
from typing import Iterator

import requests
from prometheus_client import Counter, Gauge, Histogram, disable_created_metrics
from prometheus_client.core import REGISTRY, CounterMetricFamily, GaugeMetricFamily
from prometheus_client.registry import Collector

from dhan_gateway.database import get_token_status
from dhan_gateway.ratelimit import limiters

disable_created_metrics()

UPSTREAM_REQUESTS = Counter(
    'dhan_gateway_upstream_requests_total',
    'HTTP requests to Dhan, retries included. status is the HTTP status, "timeout" or "error" (no response).',
    ['endpoint', 'status'])
UPSTREAM_DURATION = Histogram(
    'dhan_gateway_upstream_request_duration_seconds',
    'Duration of HTTP requests to Dhan, without time spent waiting for the rate limiter.',
    ['endpoint'], buckets=(0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30))
CACHE_LOOKUPS = Counter(
    'dhan_gateway_cache_lookups_total', 'Cache lookups by kind of data.', ['type', 'result'])
TOKEN_RENEWALS = Counter(
    'dhan_gateway_token_renewals_total',
    'Attempts to generate an access token via TOTP + PIN.', ['outcome'])
TOKEN_LAST_RENEWAL = Gauge(
    'dhan_gateway_token_last_renewal_timestamp_seconds',
    'Unix time of the last attempt with this outcome since the gateway started, 0 if there was none.', ['outcome'])

# Series that start at 0, so that rate() and increase() see their first event
for _endpoint in ('/optionchain', '/optionchain/expirylist', '/charts/historical', '/charts/intraday'):
    for _status in (200, 401):
        UPSTREAM_REQUESTS.labels(_endpoint, _status)
for _type in ('option_chain', 'expiry_dates', 'ohlc', 'past_option', 'underlying_price'):
    for _result in ('hit', 'miss'):
        CACHE_LOOKUPS.labels(_type, _result)
for _outcome in ('success', 'retryable_failure', 'terminal_failure'):
    TOKEN_RENEWALS.labels(_outcome)
    TOKEN_LAST_RENEWAL.labels(_outcome)


@contextmanager
def upstream_request(endpoint: str) -> Iterator[SimpleNamespace]:
    """Count and time one HTTP request to Dhan; the caller sets `.status` once there is a response."""
    call = SimpleNamespace(status='error')
    started = time.perf_counter()
    try:
        yield call
    except requests.exceptions.Timeout:
        call.status = 'timeout'
        raise
    finally:
        UPSTREAM_DURATION.labels(endpoint).observe(time.perf_counter() - started)
        UPSTREAM_REQUESTS.labels(endpoint, call.status).inc()


def count_cache_lookup(data_type: str, hit: bool) -> None:
    CACHE_LOOKUPS.labels(data_type, 'hit' if hit else 'miss').inc()


def count_renewal(result: dict) -> None:
    """Count a token_manager renewal result."""
    if result.get('success'):
        outcome = 'success'
    else:
        outcome = 'terminal_failure' if result.get('terminal') else 'retryable_failure'
    TOKEN_RENEWALS.labels(outcome).inc()
    TOKEN_LAST_RENEWAL.labels(outcome).set_to_current_time()


class StateCollector(Collector):
    """Token state and rate-limiter counters, read at scrape time."""

    def describe(self):
        # Without this, registering the collector would call collect(), and so the database, on import
        return []

    def collect(self):
        status = get_token_status()
        yield GaugeMetricFamily('dhan_gateway_token_valid', '1 if there is an access token that has not expired.',
                                value=int(status['is_valid']))
        if status['is_valid']:
            yield GaugeMetricFamily(
                'dhan_gateway_token_expiry_timestamp_seconds',
                'Unix time at which the access token expires. Absent without a valid token.',
                value=datetime.fromisoformat(status['expires_at']).timestamp())

        stats = {bucket: limiter.stats() for bucket, limiter in limiters.items()}
        for family, name, key, documentation in (
            (CounterMetricFamily, 'requests', 'requests', 'Requests let through by the rate limiter.'),
            (CounterMetricFamily, 'waits', 'waits', 'Requests the rate limiter delayed.'),
            (CounterMetricFamily, 'wait_seconds', 'wait_seconds_total', 'Time requests spent waiting.'),
            (CounterMetricFamily, 'rejections', 'rejections', 'Requests refused because the daily cap was used up.'),
            (GaugeMetricFamily, 'daily_requests', 'daily_count', 'Requests counted against the daily cap today.'),
            (GaugeMetricFamily, 'daily_limit', 'daily_limit', 'Daily cap. Only for buckets that have one.'),
        ):
            metric = family(f'dhan_gateway_rate_limit_{name}', documentation, labels=['bucket'])
            for bucket, values in stats.items():
                if key in values:
                    metric.add_metric([bucket], values[key])
            yield metric


REGISTRY.register(StateCollector())
