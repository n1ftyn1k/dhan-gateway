"""GET /metrics/prometheus: what is counted, and that each event is counted once."""
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import requests
import responses
from prometheus_client import CollectorRegistry
from prometheus_client.parser import text_string_to_metric_families

from dhan_gateway import database as db
from dhan_gateway import dhanhq_client as dc
from dhan_gateway import metrics
from dhan_gateway import token_manager as tm
from dhan_gateway.config import Config
from dhan_gateway.dhanhq_client import DhanHQError, DhanHQTokenError, dhanhq_client
from dhan_gateway.metrics import upstream_request
from dhan_gateway.ratelimit import DailyLimitExceeded, RateLimiter, limiters
from tests.conftest import TEST_API_KEY
from tests.test_market_routes import upstream  # noqa: F401
from tests.test_ratelimit import FakeClock

API = "https://api.dhan.co/v2"
TOKEN = "eyJ.secret-token.x"


@pytest.fixture
def scrape(client):
    def scrape():
        """{(sample name, (label values...)): value}; labels in name order."""
        resp = client.get("/metrics/prometheus", headers={"Authorization": f"Bearer {TEST_API_KEY}"})
        assert resp.status_code == 200
        return {(sample.name, tuple(value for _, value in sorted(sample.labels.items()))): sample.value
                for family in text_string_to_metric_families(resp.get_data(as_text=True))
                for sample in family.samples}
    return scrape


@pytest.fixture
def changes(scrape):
    """Call with a function: runs it and returns the dhan_gateway_ counters it moved, and by how much."""
    def changes(action):
        before = scrape()
        action()
        return {key: value - before.get(key, 0) for key, value in scrape().items()
                if key[0].startswith("dhan_gateway_") and key[0].endswith("_total") and value != before.get(key, 0)}
    return changes


@pytest.fixture
def token(monkeypatch):
    monkeypatch.setattr(dc.token_manager, "get_valid_token", lambda: TOKEN)
    monkeypatch.setattr(dc.time, "sleep", lambda _: None)


@pytest.fixture
def empty_store():
    db.init_database()
    with db.get_db_session() as session:
        session.query(db.DhanHQToken).delete()
        session.commit()


class TestEndpoint:
    def test_is_prometheus_text(self, client, auth_headers):
        resp = client.get("/metrics/prometheus", headers=auth_headers)
        assert resp.mimetype == "text/plain"
        assert "version=" in resp.content_type

    def test_secrets_are_not_exposed(self, client, auth_headers, empty_store):
        db.save_token(TOKEN, "1000000001", expires_at=datetime.now(timezone.utc) + timedelta(hours=1))
        text = client.get("/metrics/prometheus", headers=auth_headers).get_data(as_text=True)
        for secret in (TOKEN, "1000000001", TEST_API_KEY, Config.DHANHQ_TOTP_SECRET):
            assert secret not in text

    def test_registering_the_collector_does_not_read_the_database(self, monkeypatch):
        """It is registered on import, before the database is set up."""
        def fail():
            raise AssertionError("database read")

        monkeypatch.setattr(metrics, "get_token_status", fail)
        CollectorRegistry(auto_describe=True).register(metrics.StateCollector())

    def test_every_metric_is_documented(self, client, auth_headers, empty_store):
        # The expiry is only exposed with a valid token
        db.save_token(TOKEN, "1000000001", expires_at=datetime.now(timezone.utc) + timedelta(hours=1))
        text = client.get("/metrics/prometheus", headers=auth_headers).get_data(as_text=True)
        exposed = set(re.findall(r"^# TYPE (dhan_gateway_\w+)", text, re.M))
        docs = (Path(__file__).parent.parent / "docs/monitoring.md").read_text()
        assert exposed == set(re.findall(r"^\| `(dhan_gateway_\w+)", docs, re.M))
        assert not [name for name in exposed if name.endswith("_created")]


class TestUpstreamRequests:
    def test_market_data_results_start_at_zero(self, scrape):
        """Without this, an alert on the first 401 after a restart cannot fire."""
        samples = scrape()
        for endpoint in ("/optionchain", "/optionchain/expirylist", "/charts/historical", "/charts/intraday"):
            for status in ("200", "401"):
                assert ("dhan_gateway_upstream_requests_total", (endpoint, status)) in samples

    def test_each_attempt_is_counted_with_its_status(self, changes, scrape, token):
        durations = "dhan_gateway_upstream_request_duration_seconds_count", ("/optionchain",)
        before = scrape().get(durations, 0)
        with responses.RequestsMock() as mock:
            mock.post(f"{API}/optionchain", status=500)
            mock.post(f"{API}/optionchain", status=429)
            mock.post(f"{API}/optionchain", json={"data": {}})
            seen = changes(lambda: dhanhq_client._make_request("/optionchain", {}))
        for status in ("500", "429", "200"):
            assert seen["dhan_gateway_upstream_requests_total", ("/optionchain", status)] == 1
        assert scrape()[durations] - before == 3

    def test_duration_is_in_seconds(self, scrape):
        name = "dhan_gateway_upstream_request_duration_seconds_sum"
        before = scrape().get((name, ("/optionchain",)), 0)
        with upstream_request("/optionchain") as call:
            time.sleep(0.05)
            call.status = 200
        assert 0.05 <= scrape()[name, ("/optionchain",)] - before < 1

    @pytest.mark.parametrize("error,status", [
        (requests.exceptions.ReadTimeout(), "timeout"), (requests.exceptions.ConnectionError(), "error"),
    ])
    def test_requests_without_a_response_are_counted(self, changes, token, error, status):
        def call():
            with pytest.raises(DhanHQError):
                dhanhq_client._make_request("/charts/historical", {}, max_retries=2)

        with responses.RequestsMock() as mock:
            mock.post(f"{API}/charts/historical", body=error)
            seen = changes(call)
        assert seen["dhan_gateway_upstream_requests_total", ("/charts/historical", status)] == 2

    def test_no_token_means_no_upstream_request(self, changes, monkeypatch):
        monkeypatch.setattr(dc.token_manager, "get_valid_token", lambda: None)

        def call():
            with pytest.raises(DhanHQTokenError):
                dhanhq_client._make_request("/optionchain", {})

        assert changes(call) == {}

    def test_token_checks_are_counted(self, changes):
        with responses.RequestsMock() as mock:
            mock.get(f"{API}/profile", status=401)
            seen = changes(lambda: tm.token_manager.validate_token(TOKEN))
        assert seen["dhan_gateway_upstream_requests_total", ("/profile", "401")] == 1

    def test_consent_flow_is_counted(self, changes, monkeypatch):
        monkeypatch.setattr(tm.token_manager, "api_key", "app-id")
        monkeypatch.setattr(tm.token_manager, "api_secret", "app-secret")

        def call():
            tm.token_manager.initiate_oauth_flow()
            tm.token_manager.complete_oauth_flow("token-id")

        with responses.RequestsMock() as mock:
            mock.post("https://auth.dhan.co/app/generate-consent", json={"status": "error"})
            mock.post("https://auth.dhan.co/app/consumeApp-consent", status=404)
            mock.post("https://auth.dhan.co/app/consume-consent", status=400)
            seen = changes(call)
        assert seen == {
            ("dhan_gateway_upstream_requests_total", ("/app/generate-consent", "200")): 1,
            ("dhan_gateway_upstream_requests_total", ("/app/consumeApp-consent", "404")): 1,
            ("dhan_gateway_upstream_requests_total", ("/app/consume-consent", "400")): 1,
        }


class TestRenewals:
    @pytest.mark.parametrize("body,outcome", [
        ({"accessToken": TOKEN, "expiryTime": "2030-01-01T00:00:00"}, "success"),
        ({"status": "error", "message": "Invalid TOTP"}, "retryable_failure"),
        ({"status": "error", "message": "Invalid Pin"}, "terminal_failure"),
    ])
    def test_outcome(self, changes, empty_store, body, outcome):
        with responses.RequestsMock() as mock:
            mock.post(tm.GENERATE_TOKEN_URL, json=body)
            seen = changes(tm.token_manager.renew_token)
        assert seen == {
            ("dhan_gateway_token_renewals_total", (outcome,)): 1,
            ("dhan_gateway_upstream_requests_total", ("/app/generateAccessToken", "200")): 1,
        }

    def test_time_of_the_last_attempt_is_kept_per_outcome(self, scrape, empty_store):
        def renew(body):
            with responses.RequestsMock() as mock:
                mock.post(tm.GENERATE_TOKEN_URL, json=body)
                tm.token_manager.renew_token()
            samples = scrape()
            return {outcome: samples["dhan_gateway_token_last_renewal_timestamp_seconds", (outcome,)]
                    for outcome in ("success", "retryable_failure", "terminal_failure")}

        started = time.time()
        failed = renew({"status": "error", "message": "Invalid Pin"})
        assert started <= failed["terminal_failure"] <= time.time()
        assert failed["terminal_failure"] > failed["success"]
        renewed = renew({"accessToken": TOKEN, "expiryTime": "2030-01-01T00:00:00"})
        assert renewed["success"] > renewed["terminal_failure"] == failed["terminal_failure"]

    def test_missing_credentials_are_a_terminal_failure(self, changes, monkeypatch):
        monkeypatch.setattr(Config, "DHANHQ_PIN", "")
        assert changes(tm.token_manager.renew_token) == {
            ("dhan_gateway_token_renewals_total", ("terminal_failure",)): 1}

    def test_renewal_shared_by_threads_is_counted_once(self, changes, monkeypatch):
        started, release = threading.Event(), threading.Event()

        def slow_renewal():
            started.set()
            release.wait(5)
            return {"success": False, "terminal": False, "error": "e"}

        monkeypatch.setattr(tm.token_manager, "_renew_token", slow_renewal)

        def renew_together():
            first = threading.Thread(target=tm.token_manager.renew_token)
            first.start()
            started.wait(5)
            second = threading.Thread(target=tm.token_manager.renew_token)
            second.start()
            release.set()
            first.join()
            second.join()

        assert changes(renew_together) == {("dhan_gateway_token_renewals_total", ("retryable_failure",)): 1}

    def test_outcomes_start_at_zero(self, scrape):
        """Without this, increase() misses the first failure after a restart."""
        samples = scrape()
        for outcome in ("success", "retryable_failure", "terminal_failure"):
            assert ("dhan_gateway_token_renewals_total", (outcome,)) in samples


class TestCache:
    @pytest.mark.parametrize("path,cold", [
        ("expiry-dates/NIFTY", {("miss", "expiry_dates")}),
        ("option-chain/NIFTY/2026-12-29", {("miss", "option_chain")}),
        ("underlying-price/NIFTY", {("miss", "underlying_price"), ("miss", "expiry_dates"), ("miss", "option_chain")}),
        ("ohlc/daily/NIFTY?from_date=2026-11-01&to_date=2026-11-10", {("miss", "ohlc")}),
    ])
    def test_miss_then_hit(self, client, auth_headers, changes, upstream, path, cold):  # noqa: F811
        def get():
            assert client.get(f"/api/v1/{path}", headers=auth_headers).status_code == 200

        name = "dhan_gateway_cache_lookups_total"
        data_type = path.split("/")[0].replace("-", "_")
        assert changes(get) == {(name, labels): 1 for labels in cold}
        assert changes(get) == {(name, ("hit", data_type)): 1}

    def test_request_that_waited_for_another_ones_fetch_is_a_hit(self, client, auth_headers, changes, upstream):  # noqa: F811
        upstream.delay = 0.3

        def get_together():
            threads = [threading.Thread(target=lambda: client.application.test_client().get(
                "/api/v1/expiry-dates/NIFTY", headers=auth_headers)) for _ in range(3)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()

        name = "dhan_gateway_cache_lookups_total"
        assert changes(get_together) == {(name, ("miss", "expiry_dates")): 1, (name, ("hit", "expiry_dates")): 2}

    def test_lookups_start_at_zero(self, scrape):
        samples = scrape()
        for data_type in ("option_chain", "expiry_dates", "ohlc", "underlying_price"):
            for result in ("hit", "miss"):
                assert ("dhan_gateway_cache_lookups_total", (result, data_type)) in samples


class TestRateLimits:
    def test_waits_and_daily_cap(self, scrape, monkeypatch):
        clock = FakeClock()
        limiter = RateLimiter("data", 1, 2, daily_limit=2, clock=clock, sleep=clock.sleep, now=lambda: clock.wall)
        monkeypatch.setitem(limiters, "data", limiter)
        limiter.acquire()
        limiter.acquire()
        for _ in range(3):
            with pytest.raises(DailyLimitExceeded):
                limiter.acquire()

        samples = scrape()
        expected = {"requests_total": 2, "waits_total": 1, "wait_seconds_total": 2, "rejections_total": 3,
                    "daily_requests": 2, "daily_limit": 2}
        assert {name: samples[f"dhan_gateway_rate_limit_{name}", ("data",)] for name in expected} == expected

    def test_every_bucket_is_listed_and_only_capped_ones_have_a_daily_limit(self, scrape):
        samples = scrape()
        for bucket in limiters:
            assert ("dhan_gateway_rate_limit_requests_total", (bucket,)) in samples
        assert [labels for name, labels in samples if name == "dhan_gateway_rate_limit_daily_limit"] == [("data",)]


class TestToken:
    def test_no_token(self, scrape, empty_store):
        samples = scrape()
        assert samples["dhan_gateway_token_valid", ()] == 0
        assert ("dhan_gateway_token_expiry_timestamp_seconds", ()) not in samples

    def test_expiry(self, scrape, empty_store):
        expires_at = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(hours=20)
        db.save_token(TOKEN, "1000000001", expires_at=expires_at)
        samples = scrape()
        assert samples["dhan_gateway_token_valid", ()] == 1
        assert samples["dhan_gateway_token_expiry_timestamp_seconds", ()] == expires_at.timestamp()

    def test_scrape_does_not_write_last_used(self, scrape, empty_store):
        db.save_token(TOKEN, "1000000001", expires_at=datetime.now(timezone.utc) + timedelta(hours=1))
        scrape()
        assert db.get_active_token(touch=False).last_used is None
