"""API key enforcement, open probes, browser session login, removed TOTP route."""
import pytest

from tests.conftest import TEST_API_KEY

PROTECTED = [
    "/",
    "/metrics",
    "/metrics/prometheus",
    "/api/v1/auth/status",
    "/api/v1/option-chain/NIFTY",
    "/api/v1/ohlc/daily/NIFTY",
    "/auth/manual/status.json",
]


@pytest.mark.parametrize("path", ["/health", "/liveness", "/ready"])
def test_probes_are_open(client, path):
    assert client.get(path).status_code == 200


@pytest.mark.parametrize("path", PROTECTED)
def test_api_key_required(client, path):
    resp = client.get(path)
    assert resp.status_code == 401
    assert resp.get_json()["error"] == "Unauthorized"


@pytest.mark.parametrize("headers", [
    {"X-API-Key": "wrong"},
    {"Authorization": "Bearer wrong"},
    {"Authorization": f"Basic {TEST_API_KEY}"},
    {"X-API-Key": TEST_API_KEY + "x"},
])
def test_api_key_rejected(client, headers):
    assert client.get("/api/v1/auth/status", headers=headers).status_code == 401


@pytest.mark.parametrize("headers", [
    {"X-API-Key": TEST_API_KEY},
    {"Authorization": f"Bearer {TEST_API_KEY}"},
])
def test_api_key_accepted(client, headers):
    resp = client.get("/api/v1/auth/status", headers=headers)
    assert resp.status_code == 200
    assert resp.get_json()["success"] is True


@pytest.mark.parametrize("path", [
    "/liveness", "/", "/api/v1/ohlc/daily/%3Csvg%3E", "/no-such-page", "/auth/login", "/docs",
])
def test_browsers_never_guess_the_content_type(client, auth_headers, path):
    assert client.get(path, headers=auth_headers).headers["X-Content-Type-Options"] == "nosniff"


def test_metrics_with_key(client, auth_headers):
    assert client.get("/metrics", headers=auth_headers).status_code == 200


def test_totp_code_route_is_gone(client, auth_headers):
    assert client.get("/api/v1/auth/totp-code", headers=auth_headers).status_code == 404
    assert client.get("/api/v1/auth/totp-code?raw=true", headers=auth_headers).status_code == 404


def test_no_route_exposes_totp(app):
    assert not [rule.rule for rule in app.url_map.iter_rules() if "totp" in rule.rule.lower()]


def test_cors_off_by_default(client, auth_headers):
    resp = client.get("/api/v1/auth/status", headers={**auth_headers, "Origin": "https://example.com"})
    assert "Access-Control-Allow-Origin" not in resp.headers


class TestBrowserLogin:
    def test_manual_page_redirects_to_login(self, client):
        resp = client.get("/auth/manual")
        assert resp.status_code == 302
        assert resp.headers["Location"].endswith("/auth/login")

    def test_login_page_is_open(self, client):
        assert client.get("/auth/login").status_code == 200

    def test_wrong_key_is_rejected(self, client):
        assert client.post("/auth/login", data={"api_key": "wrong"}).status_code == 401
        assert client.get("/auth/manual").status_code == 302

    def test_login_grants_browser_pages_only(self, client):
        resp = client.post("/auth/login", data={"api_key": TEST_API_KEY})
        assert resp.status_code == 302
        assert client.get("/auth/manual").status_code == 200
        assert client.get("/auth/manual/status.json").status_code == 200
        # The session cookie must not unlock the API (CSRF protection)
        assert client.get("/api/v1/auth/status").status_code == 401

    def test_logout(self, client):
        client.post("/auth/login", data={"api_key": TEST_API_KEY})
        client.post("/auth/logout")
        assert client.get("/auth/manual").status_code == 302
