"""Per-endpoint upstream rate limits, on a fake clock (no rate-limit sleeps, no network)."""
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest

from dhan_gateway import dhanhq_client as dc
from dhan_gateway.cache_manager import cache_manager
from dhan_gateway.dhanhq_client import DhanHQError, DhanHQRateLimitError
from dhan_gateway.ratelimit import DailyLimitExceeded, RateLimiter, bucket_for, build_limiters


class FakeClock:
    """Monotonic clock whose sleep() advances time instead of blocking."""

    def __init__(self):
        self.now = 1000.0
        self.sleeps = []
        self.wall = datetime(2026, 12, 14, 21, 0, tzinfo=ZoneInfo("Asia/Kolkata"))
        self._thread = threading.local()

    def __call__(self):
        self._thread.last_read = self.now
        return self.now

    @property
    def last_read(self):
        """The time this thread last read: after acquire(), the grant time it used."""
        return self._thread.last_read

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds

    def wall_now(self):
        return self.wall

    @property
    def slept(self):
        return sum(self.sleeps)

    def kwargs(self):
        return {"clock": self, "sleep": self.sleep, "now": self.wall_now}


class Limits:
    """Dhan's documented limits, independent of the test environment's overrides."""
    RATE_LIMIT_OPTION_CHAIN_SECONDS = 3.0
    RATE_LIMIT_OPTION_CHAIN_SCRIPS = 10
    RATE_LIMIT_OPTION_CHAIN_SCRIPS_WINDOW = 8.0
    RATE_LIMIT_DATA_PER_SECOND = 5
    RATE_LIMIT_DATA_PER_DAY = 100000
    RATE_LIMIT_QUOTE_PER_SECOND = 1
    RATE_LIMIT_OTHER_PER_SECOND = 20
    TIMEZONE = "Asia/Kolkata"


@pytest.fixture
def clock():
    return FakeClock()


@pytest.fixture
def limiters(clock):
    return build_limiters(Limits, **clock.kwargs())


class TestBuckets:
    @pytest.mark.parametrize("endpoint,bucket", [
        ("/optionchain", "option_chain"),
        ("/optionchain/expirylist", "option_chain"),
        ("/charts/historical", "data"),
        ("/charts/intraday", "data"),
        ("/marketfeed/ltp", "quote"),
        ("/profile", "other"),
    ])
    def test_endpoint_to_bucket(self, endpoint, bucket):
        assert bucket_for(endpoint) == bucket

    def test_ohlc_is_not_delayed_by_a_preceding_option_chain_call(self, limiters, clock):
        limiters["option_chain"].acquire("13")
        limiters["data"].acquire()
        assert clock.slept == 0


class TestOptionChainBucket:
    def test_second_call_within_3s_waits(self, limiters, clock):
        chain = limiters["option_chain"]
        assert chain.acquire("13") == 0
        clock.now += 1
        assert chain.acquire("13") == pytest.approx(2)
        assert clock.slept == pytest.approx(2)

    def test_call_after_3s_does_not_wait(self, limiters, clock):
        chain = limiters["option_chain"]
        chain.acquire("13")
        clock.now += 3
        assert chain.acquire("25") == 0

    def _scrip_limiter(self, clock):
        # Interval off, so only the unique-scrip window can delay a call
        return RateLimiter("option_chain", unique_keys=10, unique_window=8, **clock.kwargs())

    def test_11th_unique_scrip_within_8s_waits_for_the_oldest_to_leave(self, clock):
        chain = self._scrip_limiter(clock)
        for scrip in range(10):
            chain.acquire(str(scrip))
            clock.now += 0.5
        assert clock.slept == 0  # t = start + 5s, ten scrips in the window

        assert chain.acquire("10") == pytest.approx(3)  # scrip 0 leaves at start + 8s
        assert chain.acquire("11") == pytest.approx(0.5)  # scrip 1 leaves 0.5s later

    def test_repeated_scrip_does_not_count(self, clock):
        chain = self._scrip_limiter(clock)
        for scrip in range(10):
            chain.acquire(str(scrip))
        for _ in range(5):
            chain.acquire("3")
        assert clock.slept == 0

    def test_repeating_a_scrip_keeps_it_in_the_window(self, clock):
        chain = self._scrip_limiter(clock)
        chain.acquire("0")
        clock.now += 1
        for scrip in range(1, 10):
            chain.acquire(str(scrip))
        clock.now += 6
        chain.acquire("0")  # start + 7s: scrip 0 is seen again
        clock.now += 1
        # start + 8s: scrip 0 still counts, so the window is full until scrips 1-9 leave at start + 9s
        assert chain.acquire("10") == pytest.approx(1)

    def test_scrips_leave_the_window(self, clock):
        chain = self._scrip_limiter(clock)
        for scrip in range(10):
            chain.acquire(str(scrip))
        clock.now += 8
        assert chain.acquire("10") == 0


class TestDataBucket:
    def test_sixth_call_within_1s_waits(self, limiters, clock):
        data = limiters["data"]
        for _ in range(5):
            assert data.acquire() == 0
        clock.now += 0.25
        assert data.acquire() == pytest.approx(0.75)

    def test_no_window_of_one_second_holds_more_than_five(self, limiters, clock):
        data = limiters["data"]
        grants = []
        for _ in range(23):
            data.acquire()
            grants.append(clock.now)
        assert all(later - earlier >= 1 for earlier, later in zip(grants, grants[5:], strict=False))

    def test_daily_cap_raises(self, clock):
        data = RateLimiter("data", daily_limit=3, tz_name="Asia/Kolkata", **clock.kwargs())
        for _ in range(3):
            data.acquire()
        with pytest.raises(DailyLimitExceeded, match="3 requests per day.*00:00 Asia/Kolkata") as raised:
            data.acquire()
        assert raised.value.retry_after == 3 * 3600  # the fake wall clock reads 21:00
        assert data.stats()["rejections"] == 1
        assert clock.slept == 0

    def test_daily_cap_resets_at_local_midnight(self, clock):
        data = RateLimiter("data", daily_limit=3, **clock.kwargs())
        for _ in range(3):
            data.acquire()
        clock.wall += timedelta(hours=3, seconds=1)
        assert data.acquire() == 0
        assert data.stats()["daily_count"] == 1

    def test_default_day_boundary_is_midnight_in_the_configured_timezone(self, monkeypatch):
        from datetime import timezone

        from dhan_gateway import ratelimit

        class FrozenDatetime(datetime):
            @classmethod
            def now(cls, tz=None):
                # 18:29 UTC is 23:59 IST; 18:31 UTC is 00:01 IST the next day
                return cls.utc_now.astimezone(tz)

        monkeypatch.setattr(ratelimit, "datetime", FrozenDatetime)
        data = RateLimiter("data", daily_limit=1, tz_name="Asia/Kolkata")
        FrozenDatetime.utc_now = datetime(2026, 12, 14, 18, 29, tzinfo=timezone.utc)
        data.acquire()
        with pytest.raises(DailyLimitExceeded):
            data.acquire()
        FrozenDatetime.utc_now = datetime(2026, 12, 14, 18, 31, tzinfo=timezone.utc)
        data.acquire()
        assert data.stats()["daily_count"] == 1


class TestThreadSafety:
    def test_concurrent_callers_never_exceed_the_bucket_rate(self, clock, monkeypatch):
        limiter = RateLimiter("data", max_calls=5, period=1, **clock.kwargs())
        check = limiter._delay

        def check_then_yield(now, key):
            # Let other threads run between a caller's check and its grant: without
            # the bucket lock they would all pass the check before anyone is counted
            delay = check(now, key)
            time.sleep(0.001)
            return delay

        monkeypatch.setattr(limiter, "_delay", check_then_yield)
        grants = []

        def worker():
            for _ in range(5):
                limiter.acquire()
                grants.append(clock.last_read)

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)

        grants.sort()
        assert len(grants) == 40
        assert all(later - earlier >= 1 for earlier, later in zip(grants, grants[5:], strict=False))
        assert limiter.stats()["requests"] == 40

    def test_stats_do_not_wait_for_a_sleeping_caller(self, clock):
        sleeping, release = threading.Event(), threading.Event()

        def blocking_sleep(seconds):
            sleeping.set()
            release.wait(timeout=10)
            clock.sleep(seconds)

        limiter = RateLimiter("option_chain", 1, 3, clock=clock, sleep=blocking_sleep)
        limiter.acquire()
        waiter = threading.Thread(target=limiter.acquire)
        waiter.start()
        try:
            assert sleeping.wait(timeout=10)
            reader = threading.Thread(target=limiter.stats)
            reader.start()
            reader.join(timeout=2)
            assert not reader.is_alive(), "stats() blocked behind a caller waiting on the limiter"
        finally:
            release.set()
            waiter.join(timeout=10)
        assert limiter.stats()["requests"] == 2


class TestStats:
    def test_wait_time_is_recorded(self, limiters, clock):
        chain = limiters["option_chain"]
        chain.acquire("13")
        chain.acquire("13")
        stats = chain.stats()
        assert stats["requests"] == 2
        assert stats["waits"] == 1
        assert stats["wait_seconds_total"] == pytest.approx(3)
        assert stats["rejections"] == 0

    def test_zero_disables_a_limit(self, clock):
        limiter = RateLimiter("off", max_calls=0, period=1, unique_keys=0, daily_limit=0, **clock.kwargs())
        for scrip in range(50):
            limiter.acquire(str(scrip))
        assert clock.slept == 0


class TestClientUsesLimiter:
    @pytest.fixture
    def instance(self, monkeypatch, limiters):
        monkeypatch.setattr(dc.token_manager, "get_valid_token", lambda: "eyJ.token")
        monkeypatch.setattr(dc, "log_api_request", lambda **kwargs: True)
        return dc.DhanHQClient(limiters=limiters)

    def _upstream(self, monkeypatch, status=200, payload=None):
        response = MagicMock(status_code=status, text="oops")
        response.json.return_value = payload or {}
        post = MagicMock(return_value=response)
        monkeypatch.setattr(dc.requests, "post", post)
        return post

    def test_ohlc_call_right_after_option_chain_call_is_not_delayed(self, instance, clock, monkeypatch):
        self._upstream(monkeypatch)
        instance._make_request("/optionchain", {"UnderlyingScrip": 13})
        instance._make_request("/charts/historical", {"securityId": "13"})
        assert clock.slept == 0

    def test_second_option_chain_call_waits(self, instance, clock, monkeypatch):
        self._upstream(monkeypatch)
        instance._make_request("/optionchain", {"UnderlyingScrip": 13})
        instance._make_request("/optionchain/expirylist", {"UnderlyingScrip": 25})
        assert clock.slept == pytest.approx(3)

    def test_every_retry_waits_on_the_limiter(self, instance, clock, limiters, monkeypatch):
        post = self._upstream(monkeypatch, status=500)
        with pytest.raises(DhanHQError):
            instance._make_request("/optionchain", {"UnderlyingScrip": 13})
        assert post.call_count == 3
        assert limiters["option_chain"].stats()["requests"] == 3
        assert clock.slept == pytest.approx(6)

    def test_daily_cap_raises_a_rate_limit_error_without_calling_dhan(self, instance, clock, monkeypatch):
        instance._limiters["data"] = RateLimiter("data", daily_limit=1, **clock.kwargs())
        post = self._upstream(monkeypatch)
        instance._make_request("/charts/historical", {})
        with pytest.raises(DhanHQRateLimitError):
            instance._make_request("/charts/historical", {})
        assert post.call_count == 1


class TestRoutes:
    def test_daily_cap_maps_to_429(self, client, auth_headers, clock, monkeypatch):
        cache_manager.clear_all_dhanhq()
        monkeypatch.setattr(dc.token_manager, "get_valid_token", lambda: "eyJ.token")
        exhausted = RateLimiter("data", daily_limit=1, tz_name="Asia/Kolkata", **clock.kwargs())
        exhausted.acquire()
        monkeypatch.setitem(dc.dhanhq_client._limiters, "data", exhausted)
        post = MagicMock()
        monkeypatch.setattr(dc.requests, "post", post)

        resp = client.get("/api/v1/ohlc/daily/NIFTY?from_date=2026-12-01&to_date=2026-12-10", headers=auth_headers)

        assert resp.status_code == 429
        body = resp.get_json()
        assert body["success"] is False
        assert "daily limit" in body["error"] and "Asia/Kolkata" in body["error"]
        assert resp.headers["Retry-After"] == str(3 * 3600)
        post.assert_not_called()

    def test_metrics_expose_limiter_stats(self, client, auth_headers):
        resp = client.get("/metrics", headers=auth_headers)
        buckets = resp.get_json()["rate_limits"]
        assert set(buckets) == {"option_chain", "data", "quote", "other"}
        assert {"requests", "waits", "wait_seconds_total", "rejections"} <= set(buckets["data"])


class TestConfig:
    def _config(self, tmp_path, **env):
        import os
        clean = {k: v for k, v in os.environ.items() if not k.startswith("RATE_LIMIT_")}
        clean.update(env)
        code = (
            "from dhan_gateway.config import Config as C, setup_logging; setup_logging(); "
            "print(C.RATE_LIMIT_OPTION_CHAIN_SECONDS, C.RATE_LIMIT_OPTION_CHAIN_SCRIPS, "
            "C.RATE_LIMIT_OPTION_CHAIN_SCRIPS_WINDOW, C.RATE_LIMIT_DATA_PER_SECOND, C.RATE_LIMIT_DATA_PER_DAY, "
            "C.RATE_LIMIT_QUOTE_PER_SECOND, C.RATE_LIMIT_OTHER_PER_SECOND)"
        )
        return subprocess.run([sys.executable, "-c", code], env=clean, cwd=tmp_path,
                              capture_output=True, text=True, timeout=60)

    def test_defaults_are_dhans_documented_limits(self, tmp_path):
        proc = self._config(tmp_path)
        assert proc.stdout.split() == ["3.1", "10", "8.0", "5", "100000", "1", "20"]
        assert "deprecated" not in proc.stderr

    def test_env_overrides(self, tmp_path):
        proc = self._config(tmp_path, RATE_LIMIT_OPTION_CHAIN_SECONDS="3.5", RATE_LIMIT_DATA_PER_SECOND="2",
                            RATE_LIMIT_DATA_PER_DAY="500")
        assert proc.stdout.split() == ["3.5", "10", "8.0", "2", "500", "1", "20"]

    def test_legacy_rate_limit_seconds_is_a_deprecated_alias(self, tmp_path):
        proc = self._config(tmp_path, RATE_LIMIT_SECONDS="4.2")
        assert proc.stdout.split()[0] == "4.2"
        assert "RATE_LIMIT_SECONDS is deprecated" in proc.stderr

    def test_new_name_wins_over_the_legacy_alias_without_a_warning(self, tmp_path):
        proc = self._config(tmp_path, RATE_LIMIT_SECONDS="4.2", RATE_LIMIT_OPTION_CHAIN_SECONDS="3.3")
        assert proc.stdout.split()[0] == "3.3"
        assert "deprecated" not in proc.stderr

    @pytest.mark.parametrize("name,value", [
        ("RATE_LIMIT_DATA_PER_SECOND", "2.5"),
        ("RATE_LIMIT_DATA_PER_DAY", "lots"),
        ("RATE_LIMIT_OPTION_CHAIN_SECONDS", "-1"),
        ("RATE_LIMIT_SECONDS", "fast"),
    ])
    def test_unparseable_limit_keeps_the_default_and_refuses_to_start(self, tmp_path, name, value):
        import os
        env = {k: v for k, v in os.environ.items() if not k.startswith("RATE_LIMIT_")}
        env[name] = value
        code = (
            "from dhan_gateway.config import Config as C\n"
            "print(C.RATE_LIMIT_DATA_PER_SECOND, C.RATE_LIMIT_DATA_PER_DAY, C.RATE_LIMIT_OPTION_CHAIN_SECONDS)\n"
            "try:\n    C.validate_server_config()\nexcept Exception as e:\n    print(e)\n"
        )
        proc = subprocess.run([sys.executable, "-c", code], env=env, cwd=tmp_path,
                              capture_output=True, text=True, timeout=60)
        assert proc.returncode == 0, proc.stderr
        assert proc.stdout.splitlines()[0] == "5 100000 3.1"
        assert f"{name} must be" in proc.stdout and repr(value) in proc.stdout
