"""GatewayClient: offline, against a fake requests session."""
import subprocess
import sys
from datetime import date, datetime

import pytest
import requests

from dhan_gateway.client import (
    AuthenticationError,
    BadRequestError,
    ConfigurationError,
    GatewayClient,
    GatewayError,
    GatewayUnavailableError,
    NotFoundError,
    NoTokenError,
    RateLimitedError,
)

KEY = "client-test-api-key-0123456789abcdef"
BASE = "http://gateway.test:5003"


class FakeResponse:
    def __init__(self, status=200, body=None, headers=None, text=None):
        self.status_code = status
        self._body = body
        self._text = text
        self.headers = headers or {}

    def json(self):
        if self._text is not None:
            raise ValueError("not JSON")
        return self._body


class FakeSession:
    """Records GETs and answers with a canned response (or raises a canned exception)."""

    def __init__(self, response=None, error=None):
        self.response = response or FakeResponse(body={"success": True, "data": {"ok": 1}})
        self.error = error
        self.calls = []
        self.closed = False

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if self.error:
            raise self.error
        return self.response

    def close(self):
        self.closed = True


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    monkeypatch.delenv("DHAN_GATEWAY_URL", raising=False)
    monkeypatch.delenv("DHAN_GATEWAY_API_KEY", raising=False)


def make(response=None, error=None):
    session = FakeSession(response, error)
    return GatewayClient(BASE, KEY, session=session), session


def failing(status, error="boom", headers=None):
    return make(FakeResponse(status, {"success": False, "error": error}, headers))[0]


@pytest.mark.parametrize("call, path, params", [
    (lambda c: c.option_chain("NIFTY"), "/api/v1/option-chain/NIFTY", {}),
    (lambda c: c.option_chain("NIFTY", date(2026, 12, 29)), "/api/v1/option-chain/NIFTY/2026-12-29", {}),
    (lambda c: c.option_chain("NIFTY", "2026-12-29"), "/api/v1/option-chain/NIFTY/2026-12-29", {}),
    (lambda c: c.strike_by_delta("NIFTY", date(2026, 12, 29), 0.3, "CE"),
     "/api/v1/strike-by-delta/NIFTY/2026-12-29/0.3/CE", {}),
    (lambda c: c.expiry_dates("SENSEX"), "/api/v1/expiry-dates/SENSEX", {}),
    (lambda c: c.underlying_price("BANKNIFTY"), "/api/v1/underlying-price/BANKNIFTY", {}),
    (lambda c: c.ohlc_daily("NIFTY"), "/api/v1/ohlc/daily/NIFTY", {}),
    (lambda c: c.ohlc_daily("NIFTY", date(2026, 12, 1), "2026-12-10"), "/api/v1/ohlc/daily/NIFTY",
     {"from_date": "2026-12-01", "to_date": "2026-12-10"}),
    (lambda c: c.ohlc_intraday("NIFTY", 15), "/api/v1/ohlc/intraday/NIFTY", {"interval": "15"}),
    (lambda c: c.ohlc_intraday("NIFTY", "5", datetime(2026, 12, 1, 9, 15), date(2026, 12, 2)),
     "/api/v1/ohlc/intraday/NIFTY", {"interval": "5", "from_date": "2026-12-01", "to_date": "2026-12-02"}),
    (lambda c: c.ohlc_historical("NIFTY", date(2026, 12, 1), date(2026, 12, 10)),
     "/api/v1/ohlc/historical/NIFTY/2026-12-01/2026-12-10", {}),
    (lambda c: c.ohlc_historical("NIFTY", "2026-12-01", "2026-12-10", interval=60),
     "/api/v1/ohlc/historical/NIFTY/2026-12-01/2026-12-10", {"interval": "60"}),
    (lambda c: c.past_option("NIFTY", date(2026, 6, 30), 25_000, "CE"),
     "/api/v1/past-option/NIFTY/2026-06-30/25000/CE", {}),
    (lambda c: c.past_option("NIFTY", "2026-06-30", 25_000, "PE", date(2026, 6, 24), "2026-06-26", interval=15),
     "/api/v1/past-option/NIFTY/2026-06-30/25000/PE",
     {"from_date": "2026-06-24", "to_date": "2026-06-26", "interval": "15"}),
    (lambda c: c.token_status(), "/api/v1/auth/status", {}),
    (lambda c: c.symbols(), "/api/v1/symbols", {}),
    (lambda c: c.symbols(q="HDFC", type="stock", limit=5), "/api/v1/symbols",
     {"q": "HDFC", "type": "stock", "limit": "5"}),
    (lambda c: c.market_status(), "/api/v1/market/status", {}),
    (lambda c: c.market_day(date(2026, 12, 25)), "/api/v1/market/day/2026-12-25", {}),
    (lambda c: c.market_holidays(), "/api/v1/market/holidays", {}),
    (lambda c: c.market_holidays(2027), "/api/v1/market/holidays", {"year": "2027"}),
])
def test_method_request(call, path, params):
    client, session = make()
    assert call(client) == {"ok": 1}
    (url, kwargs), = session.calls
    assert url == BASE + path
    assert kwargs["params"] == params
    assert kwargs["headers"]["X-API-Key"] == KEY
    assert kwargs["headers"]["Accept"] == "application/json"
    assert kwargs["allow_redirects"] is False
    # Past options can take the gateway most of a minute
    assert kwargs["timeout"] == (180.0 if "past-option" in path else 30.0)


def test_a_longer_timeout_also_holds_for_past_options():
    session = make()[1]
    GatewayClient(BASE, KEY, session=session, timeout=300).past_option("NIFTY", "2026-06-30", 25_000, "CE")
    assert session.calls[0][1]["timeout"] == 300


@pytest.mark.parametrize("symbol, quoted", [
    ("M&M", "M%26M"), ("INDIA VIX", "INDIA%20VIX"), ("BAJAJ-AUTO", "BAJAJ-AUTO"), ("A/B?x=1#f", "A%2FB%3Fx%3D1%23f"),
])
def test_path_segments_are_quoted(symbol, quoted):
    client, session = make()
    client.option_chain(symbol)
    assert session.calls[0][0] == f"{BASE}/api/v1/option-chain/{quoted}"


@pytest.mark.parametrize("call", [
    lambda c: c.option_chain(".."),
    lambda c: c.option_chain("."),
    lambda c: c.option_chain(""),
    lambda c: c.option_chain("NIFTY", ".."),
    lambda c: c.strike_by_delta("..", "..", "auth", "status"),
    lambda c: c.ohlc_historical("NIFTY", "2026-12-01", ""),
])
def test_path_values_that_would_change_the_route_are_rejected(call):
    client, session = make()
    with pytest.raises(ValueError, match="Invalid path value"):
        call(client)
    assert session.calls == []


def test_health_returns_body_without_envelope():
    body = {"status": "healthy", "service": "dhan-gateway"}
    client, session = make(FakeResponse(200, body))
    assert client.health() == body
    assert session.calls[0][0] == BASE + "/health"


def test_health_returns_unhealthy_report():
    body = {"status": "unhealthy", "components": {}}
    assert make(FakeResponse(503, body))[0].health() == body


def test_health_error_with_a_status_body_still_raises():
    with pytest.raises(GatewayUnavailableError) as e:
        make(FakeResponse(500, {"status": "error", "error": "Internal server error"}))[0].health()
    assert e.value.status_code == 500


def test_env_defaults(monkeypatch):
    monkeypatch.setenv("DHAN_GATEWAY_URL", "http://env.test:9/")
    monkeypatch.setenv("DHAN_GATEWAY_API_KEY", "env-key")
    session = FakeSession()
    GatewayClient(session=session, timeout=5).token_status()
    url, kwargs = session.calls[0]
    assert url == "http://env.test:9/api/v1/auth/status"
    assert kwargs["headers"]["X-API-Key"] == "env-key"
    assert kwargs["timeout"] == 5


def test_default_url_and_explicit_args_win(monkeypatch):
    assert GatewayClient(api_key=KEY).base_url == "http://127.0.0.1:5003"
    monkeypatch.setenv("DHAN_GATEWAY_URL", "http://env.test:9")
    monkeypatch.setenv("DHAN_GATEWAY_API_KEY", "env-key")
    client, session = make()
    client.token_status()
    assert session.calls[0][0].startswith(BASE)
    assert session.calls[0][1]["headers"]["X-API-Key"] == KEY


def test_missing_key_is_a_clear_error():
    with pytest.raises(ConfigurationError, match="DHAN_GATEWAY_API_KEY") as e:
        GatewayClient(BASE)
    assert isinstance(e.value, GatewayError) and isinstance(e.value, ValueError)


@pytest.mark.parametrize("status, error, expected", [
    (400, "Delta must be a decimal between 0 and 1", BadRequestError),
    (401, "Unauthorized", AuthenticationError),
    (404, "Unknown symbol: RELIANCEE.", NotFoundError),
    (429, "Daily data cap reached", RateLimitedError),
    (503, "No valid DhanHQ access token. Renew it and retry.", NoTokenError),
    (503, "Health check failed", GatewayUnavailableError),
    (500, "DhanHQ API request failed", GatewayUnavailableError),
    (502, "bad gateway", GatewayUnavailableError),
    (302, "moved", GatewayUnavailableError),
    (405, "Method not allowed", GatewayError),
])
def test_exception_mapping(status, error, expected):
    with pytest.raises(GatewayError) as e:
        failing(status, error).option_chain("NIFTY")
    assert type(e.value) is expected
    assert e.value.status_code == status
    if status != 401:
        assert error in str(e.value)


def test_no_token_error_is_a_gateway_unavailable_error():
    assert issubclass(NoTokenError, GatewayUnavailableError)


@pytest.mark.parametrize("headers, retry_after", [
    ({"Retry-After": "10800"}, 10800), ({"Retry-After": "0"}, 0), ({}, None), ({"Retry-After": "-5"}, None),
    ({"Retry-After": "Wed, 16 Dec 2026 00:00:00 GMT"}, None),
])
def test_rate_limited_carries_retry_after(headers, retry_after):
    with pytest.raises(RateLimitedError) as e:
        failing(429, "cap", headers).ohlc_daily("NIFTY")
    assert e.value.retry_after == retry_after


@pytest.mark.parametrize("response", [
    FakeResponse(200, text="<html>proxy login</html>"),
    FakeResponse(200, ["not", "an", "object"]),
    FakeResponse(200, {"success": True}),
    FakeResponse(200, {"success": False, "error": "odd"}),
    FakeResponse(200, {"success": False, "data": {"ok": 1}}),
    FakeResponse(302, text=""),
])
def test_unexpected_bodies_are_unavailable(response):
    client, _ = make(response)
    with pytest.raises(GatewayUnavailableError):
        client.token_status()


def test_health_rejects_a_body_that_is_not_a_health_report():
    with pytest.raises(GatewayUnavailableError):
        make(FakeResponse(200, {"success": True, "data": {}}))[0].health()


@pytest.mark.parametrize("error", [
    requests.ConnectionError(f"refused http://x/?k={KEY}"), requests.Timeout("slow"),
])
def test_connection_errors_are_unavailable(error):
    client, _ = make(error=error)
    with pytest.raises(GatewayUnavailableError) as e:
        client.token_status()
    assert e.value.status_code is None
    assert type(error).__name__ in str(e.value)
    assert KEY not in str(e.value)
    assert e.value.__cause__ is None
    assert e.value.__suppress_context__ is True


@pytest.mark.parametrize("status", [400, 401, 404, 429, 500, 503])
def test_api_key_never_in_exception_text(status):
    with pytest.raises(GatewayError) as e:
        failing(status, f"echoed {KEY} token").option_chain(KEY)
    assert KEY not in str(e.value)
    assert KEY not in repr(e.value)


def test_repr_hides_key():
    assert KEY not in repr(make()[0])


def test_url_credentials_stay_out_of_repr_and_errors():
    session = FakeSession(error=requests.ConnectionError("refused"))
    client = GatewayClient("http://user:hunter2@gateway.test:5003/base/", KEY, session=session)
    assert repr(client) == "GatewayClient(base_url='http://gateway.test:5003/base')"
    with pytest.raises(GatewayUnavailableError) as e:
        client.token_status()
    assert "hunter2" not in str(e.value) and "gateway.test:5003" in str(e.value)
    assert session.calls[0][0] == "http://user:hunter2@gateway.test:5003/base/api/v1/auth/status"


def test_context_manager_closes_only_its_own_session(monkeypatch):
    client, session = make()
    with client as entered:
        assert entered is client
    assert not session.closed

    own = FakeSession()
    monkeypatch.setattr(requests, "Session", lambda: own)
    with GatewayClient(BASE, KEY):
        pass
    assert own.closed


def test_imports_without_server_dependencies():
    """client.py must work on the core install: no Flask, no server-side modules."""
    code = (
        "import sys\n"
        "for name in ('flask', 'flask_cors', 'gunicorn', 'apscheduler', 'redis'):\n"
        "    sys.modules[name] = None\n"
        "import dhan_gateway.client as c\n"
        "c.GatewayClient('http://gateway.test', 'k' * 32)\n"
        "loaded = sorted(m for m in sys.modules if m.startswith('dhan_gateway'))\n"
        "assert loaded == ['dhan_gateway', 'dhan_gateway.client'], loaded\n"
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


class TestDemoWarning:
    def test_warns_once_per_client(self, recwarn):
        session = FakeSession(FakeResponse(body={"success": True, "demo": True, "data": {"ok": 1}}))
        client = GatewayClient(BASE, KEY, session=session)
        assert client.option_chain("NIFTY") == {"ok": 1}
        client.expiry_dates("NIFTY")
        assert [(w.category, w.filename) for w in recwarn] == [(UserWarning, __file__)]
        assert "made up" in str(recwarn[0].message)

        GatewayClient(BASE, KEY, session=session).option_chain("NIFTY")
        assert len(recwarn) == 2

    def test_no_warning_for_a_real_gateway(self, recwarn):
        GatewayClient(BASE, KEY, session=FakeSession()).option_chain("NIFTY")
        assert not recwarn
