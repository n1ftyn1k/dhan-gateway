"""Option chain and OHLC routes against a fake upstream (no network)."""
import threading
import time
from datetime import datetime, timedelta
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest

from dhan_gateway import dhanhq_client as dc
from dhan_gateway.cache_manager import cache_manager
from dhan_gateway.config import Config
from dhan_gateway.dhanhq_client import DhanHQError, DhanHQTokenError, dhanhq_client


def _leg(delta, security_id):
    return {"greeks": {"delta": delta, "gamma": 0.001, "theta": -4, "vega": 9}, "last_price": 100,
            "security_id": security_id}


CHAIN = {"data": {"last_price": 24010.5, "oc": {
    "23800.000000": {"ce": _leg(0.72, 1), "pe": _leg(-0.28, 2)},
    # Illiquid strike: Dhan sends no greeks, which maps to delta 0
    "23900.000000": {"ce": {"last_price": 0, "security_id": 3}, "pe": {"last_price": 0, "security_id": 4}},
    "24000.000000": {"ce": _leg(0.51, 5), "pe": _leg(-0.49, 6)},
    "24200.000000": {"ce": _leg(0.29, 7), "pe": _leg(-0.71, 8)},
}}}
CANDLES = {"open": [1.0], "high": [2.0], "low": [0.5], "close": [1.5], "volume": [10], "timestamp": [1794249000]}
# One minute at the money and one far out of reach, on 1 December 2026 from 10:00
PAST_OPTION = {"data": {"ce": {
    "timestamp": [1796099400, 1796099460], "open": [80, 80], "high": [82, 82], "low": [79, 79], "close": [81, 81],
    "volume": [65, 65], "oi": [650, 650], "strike": [25000, 26000], "spot": [25010, 26010]}}}


class FakeUpstream:
    def __init__(self):
        self.calls = []
        self.delay = 0
        self.error = None

    def __call__(self, endpoint, data=None, **kwargs):
        self.calls.append((endpoint, data))
        if self.delay:
            time.sleep(self.delay)
        if self.error:
            raise self.error
        if endpoint == "/optionchain/expirylist":
            return {"data": ["2026-12-29", "2027-01-05"]}
        if endpoint == "/optionchain":
            return CHAIN
        if endpoint == "/charts/rollingoption":
            return PAST_OPTION
        return CANDLES

    def count(self, endpoint):
        return sum(1 for called, _ in self.calls if called == endpoint)


@pytest.fixture
def upstream(monkeypatch):
    cache_manager.clear_all_dhanhq()
    fake = FakeUpstream()
    monkeypatch.setattr(dhanhq_client, "_make_request", fake)
    yield fake
    cache_manager.clear_all_dhanhq()


def _today():
    return datetime.now(ZoneInfo(Config.TIMEZONE)).date()


class TestErrors:
    def test_upstream_error_detail_is_not_returned(self, client, auth_headers, upstream):
        upstream.error = DhanHQError("API request failed with status 500: internal-detail-xyz")
        resp = client.get("/api/v1/option-chain/NIFTY/2026-12-29", headers=auth_headers)
        assert resp.status_code == 500
        assert resp.get_json() == {"success": False, "error": "DhanHQ API request failed",
                                   "timestamp": resp.get_json()["timestamp"]}

    def test_unexpected_error_detail_is_not_returned(self, client, auth_headers, upstream):
        upstream.error = RuntimeError("internal-detail-xyz")
        for path in ("/api/v1/option-chain/NIFTY/2026-12-29", "/api/v1/ohlc/daily/NIFTY"):
            resp = client.get(path, headers=auth_headers)
            assert resp.status_code == 500
            assert "internal-detail-xyz" not in resp.get_data(as_text=True)

    def test_missing_token_is_503(self, client, auth_headers, monkeypatch):
        cache_manager.clear_all_dhanhq()
        monkeypatch.setattr(dc.token_manager, "get_valid_token", lambda: None)
        for path in ("/api/v1/option-chain/NIFTY/2026-12-29", "/api/v1/ohlc/daily/NIFTY"):
            resp = client.get(path, headers=auth_headers)
            assert resp.status_code == 503
            assert "token" in resp.get_json()["error"].lower()

    def test_unknown_symbol_is_404(self, client, auth_headers, upstream):
        assert client.get("/api/v1/option-chain/DOGE", headers=auth_headers).status_code == 404
        assert upstream.calls == []


class TestOptionChain:
    def test_second_request_is_served_from_cache(self, client, auth_headers, upstream):
        first = client.get("/api/v1/option-chain/NIFTY", headers=auth_headers).get_json()
        second = client.get("/api/v1/option-chain/NIFTY", headers=auth_headers).get_json()
        assert first["cache_hit"] is False and second["cache_hit"] is True
        assert first["data"]["expiry"] == "2026-12-29"
        assert upstream.count("/optionchain") == 1 and upstream.count("/optionchain/expirylist") == 1

    def test_concurrent_misses_make_one_upstream_call(self, app, auth_headers, upstream):
        upstream.delay = 0.2
        statuses = []

        def hit():
            statuses.append(app.test_client().get("/api/v1/option-chain/NIFTY/2026-12-29",
                                                  headers=auth_headers).status_code)

        threads = [threading.Thread(target=hit) for _ in range(5)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert statuses == [200] * 5
        assert upstream.count("/optionchain") == 1

    def test_underlying_price_reuses_the_cached_chain(self, client, auth_headers, upstream):
        resp = client.get("/api/v1/underlying-price/NIFTY", headers=auth_headers)
        assert resp.get_json()["data"] == {"symbol": "NIFTY", "price": 24010.5}
        client.get("/api/v1/option-chain/NIFTY", headers=auth_headers)
        client.get("/api/v1/expiry-dates/NIFTY", headers=auth_headers)
        assert upstream.count("/optionchain") == 1 and upstream.count("/optionchain/expirylist") == 1


class TestStrikeByDelta:
    URL = "/api/v1/strike-by-delta/NIFTY/2026-12-29/{}/{}"

    def test_one_upstream_call_then_cache(self, client, auth_headers, upstream):
        data = client.get(self.URL.format("0.3", "CE"), headers=auth_headers).get_json()["data"]
        assert data["strike_price"] == 24200.0
        assert data["details"]["actual_delta"] == 0.29
        assert data["underlying_price"] == 24010.5
        client.get(self.URL.format("0.5", "PE"), headers=auth_headers)
        assert upstream.count("/optionchain") == 1

    def test_strikes_without_delta_are_skipped(self, client, auth_headers, upstream):
        # Nearest by raw value to 0.05 would be the greek-less 23900 strike (delta 0)
        data = client.get(self.URL.format("0.05", "CE"), headers=auth_headers).get_json()["data"]
        assert data["strike_price"] == 24200.0

    @pytest.mark.parametrize("delta,option_type,strike", [
        ("1", "CE", 23800.0), ("-0.3", "PE", 23800.0), ("0.3", "pe", 23800.0), (".5", "CE", 24000.0),
    ])
    def test_accepts_integers_and_negatives(self, client, auth_headers, upstream, delta, option_type, strike):
        resp = client.get(self.URL.format(delta, option_type), headers=auth_headers)
        assert resp.status_code == 200
        assert resp.get_json()["data"]["strike_price"] == strike

    @pytest.mark.parametrize("delta", ["abc", "0", "1.5", "-2", "nan", "inf"])
    def test_bad_delta_is_400(self, client, auth_headers, upstream, delta):
        assert client.get(self.URL.format(delta, "CE"), headers=auth_headers).status_code == 400
        assert upstream.calls == []

    def test_bad_option_type_is_400(self, client, auth_headers, upstream):
        assert client.get(self.URL.format("0.3", "XX"), headers=auth_headers).status_code == 400


class TestOhlc:
    @pytest.fixture
    def cache_ttls(self, monkeypatch):
        ttls = []
        real_set = cache_manager.set

        def spy(key_type, data, ttl_seconds=None, **kwargs):
            ttls.append(ttl_seconds)
            return real_set(key_type, data, ttl_seconds, **kwargs)

        monkeypatch.setattr(cache_manager, "set", spy)
        return ttls

    def test_daily_to_date_is_inclusive(self, client, auth_headers, monkeypatch):
        """Dhan's toDate is exclusive: the gateway sends the day after."""
        cache_manager.clear_all_dhanhq()
        sent = []
        monkeypatch.setattr(dhanhq_client, "_make_request", lambda endpoint, data: sent.append(data) or CANDLES)
        resp = client.get("/api/v1/ohlc/daily/NIFTY?from_date=2026-12-01&to_date=2026-12-10", headers=auth_headers)
        body = resp.get_json()["data"]
        assert (body["from_date"], body["to_date"], body["count"]) == ("2026-12-01", "2026-12-10", 1)
        assert sent[0]["fromDate"] == "2026-12-01"
        assert sent[0]["toDate"] == "2026-12-11"
        cache_manager.clear_all_dhanhq()

    def test_closed_range_is_cached_long_and_open_range_short(self, client, auth_headers, upstream, cache_ttls):
        today = _today()
        past = (today - timedelta(days=10)).isoformat()
        client.get(f"/api/v1/ohlc/daily/NIFTY?from_date={past}&to_date={(today - timedelta(days=1)).isoformat()}",
                   headers=auth_headers)
        client.get(f"/api/v1/ohlc/daily/NIFTY?from_date={past}&to_date={today.isoformat()}", headers=auth_headers)
        client.get("/api/v1/ohlc/intraday/NIFTY?interval=5", headers=auth_headers)
        assert cache_ttls == [None, Config.CACHE_OPTION_CHAIN_TTL, Config.CACHE_OPTION_CHAIN_TTL]

    def test_cached_response_has_same_shape(self, client, auth_headers, upstream):
        url = "/api/v1/ohlc/historical/NIFTY/2026-11-01/2026-11-10?interval=15"
        first = client.get(url, headers=auth_headers).get_json()
        second = client.get(url, headers=auth_headers).get_json()
        assert second["cache_hit"] is True
        assert first["data"] == second["data"]
        assert first["data"]["interval"] == "15 minutes"
        assert len(upstream.calls) == 1

    @pytest.mark.parametrize("url", [
        "/api/v1/ohlc/daily/NIFTY?from_date=2026-12-10&to_date=2026-12-01",
        "/api/v1/ohlc/intraday/NIFTY?interval=5&from_date=2026-12-10&to_date=2026-12-01",
        "/api/v1/ohlc/intraday/NIFTY?interval=5&from_date=2026-01-01&to_date=2026-06-01",
        "/api/v1/ohlc/historical/NIFTY/2026-01-01/2026-06-01?interval=5",
        "/api/v1/ohlc/historical/NIFTY/2026-06-01/2026-01-01",
        "/api/v1/ohlc/intraday/NIFTY?interval=7",
        "/api/v1/ohlc/intraday/NIFTY",
        "/api/v1/ohlc/daily/NIFTY?from_date=01-12-2026",
    ])
    def test_bad_ranges_are_400(self, client, auth_headers, upstream, url):
        assert client.get(url, headers=auth_headers).status_code == 400
        assert upstream.calls == []

    def test_90_day_intraday_range_is_allowed(self, client, auth_headers, upstream):
        url = "/api/v1/ohlc/intraday/NIFTY?interval=60&from_date=2026-01-01&to_date=2026-04-01"
        assert client.get(url, headers=auth_headers).status_code == 200


class TestClientRetries:
    @pytest.fixture
    def client_with_token(self, monkeypatch):
        monkeypatch.setattr(dc.token_manager, "get_valid_token", lambda: "eyJ.token")
        monkeypatch.setattr(dc, "log_api_request", lambda **kwargs: True)
        waits = []
        instance = dc.DhanHQClient()
        monkeypatch.setattr(instance, "_wait_for_rate_limit", lambda endpoint, data=None: waits.append(1))
        return instance, waits

    def test_every_retry_goes_through_the_rate_limiter(self, client_with_token, monkeypatch):
        instance, waits = client_with_token
        post = MagicMock(return_value=MagicMock(status_code=500, text="oops"))
        monkeypatch.setattr(dc.requests, "post", post)
        with pytest.raises(DhanHQError):
            instance._make_request("/optionchain", {})
        assert post.call_count == 3
        assert len(waits) == 3

    def test_401_is_not_retried_with_the_same_token(self, client_with_token, monkeypatch):
        instance, _ = client_with_token
        post = MagicMock(return_value=MagicMock(status_code=401, text=""))
        monkeypatch.setattr(dc.requests, "post", post)
        with pytest.raises(DhanHQTokenError):
            instance._make_request("/optionchain", {})
        assert post.call_count == 1

    def test_no_token_raises_token_error(self, monkeypatch):
        monkeypatch.setattr(dc.token_manager, "get_valid_token", lambda: None)
        with pytest.raises(DhanHQTokenError):
            dc.DhanHQClient()._make_request("/optionchain", {})
