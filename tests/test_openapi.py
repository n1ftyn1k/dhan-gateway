"""The generated OpenAPI document, the /docs page, and their access rules."""
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from openapi_spec_validator import validate

from dhan_gateway import __version__
from dhan_gateway.cache_manager import cache_manager
from dhan_gateway.dhanhq_client import dhanhq_client
from dhan_gateway.openapi import OPERATIONS, openapi_path
from dhan_gateway.routes import auth as auth_routes
from dhan_gateway.routes import health as health_routes
from tests.conftest import TEST_API_KEY
from tests.contract import check_response
from tests.test_market_routes import FakeUpstream

BROWSER_PATHS = {"/docs", "/openapi.json"}
MARKET_URLS = [
    "/api/v1/option-chain/NIFTY",
    "/api/v1/option-chain/NIFTY/2026-12-29",
    "/api/v1/strike-by-delta/NIFTY/2026-12-29/0.3/CE",
    "/api/v1/expiry-dates/NIFTY",
    "/api/v1/underlying-price/NIFTY",
    "/api/v1/symbols",
    "/api/v1/ohlc/daily/NIFTY",
    "/api/v1/ohlc/intraday/NIFTY?interval=5",
    "/api/v1/ohlc/historical/NIFTY/2026-11-01/2026-11-10",
]
OTHER_URLS = ["/", "/health", "/ready", "/liveness", "/metrics", "/api/v1/auth/status"]


@pytest.fixture
def spec(client, auth_headers):
    return client.get("/openapi.json", headers=auth_headers).get_json()


@pytest.fixture
def upstream(monkeypatch):
    cache_manager.clear_all_dhanhq()
    monkeypatch.setattr(dhanhq_client, "_make_request", FakeUpstream())
    yield
    cache_manager.clear_all_dhanhq()


def _operations(spec):
    return {(method.upper(), path): operation
            for path, item in spec["paths"].items() for method, operation in item.items()}


class TestDocument:
    def test_is_valid_openapi(self, spec):
        validate(spec)
        assert spec["openapi"].startswith("3.1")
        assert spec["info"]["version"] == __version__

    def test_covers_every_route_except_the_browser_pages(self, app, spec):
        routes = {
            (method, openapi_path(rule.rule))
            for rule in app.url_map.iter_rules() for method in rule.methods - {"HEAD", "OPTIONS"}
            if rule.endpoint != "static" and not rule.rule.startswith("/auth/") and rule.rule not in BROWSER_PATHS
        }
        assert set(_operations(spec)) == routes
        assert len(OPERATIONS) == len(routes), "OPERATIONS describes a route that no longer exists"

    def test_path_parameters_match_the_path(self, spec):
        for (_, path), operation in _operations(spec).items():
            declared = [p["name"] for p in operation.get("parameters", []) if p["in"] == "path"]
            assert declared == re.findall(r"{(\w+)}", path)

    def test_operation_ids_are_unique(self, spec):
        ids = [operation["operationId"] for operation in _operations(spec).values()]
        assert len(ids) == len(set(ids))

    def test_only_the_probes_are_marked_open(self, spec):
        open_paths = {path for (_, path), operation in _operations(spec).items() if operation.get("security") == []}
        assert open_paths == {"/health", "/liveness", "/ready"}

    def test_readme_endpoint_table_matches(self, spec):
        readme = (Path(__file__).parent.parent / "README.md").read_text()
        rows = re.findall(r"^\| (GET|POST) \| `([^`?]+)", readme, re.M)
        table = {(method, path) for method, path in rows if not path.startswith("/auth/") and path not in BROWSER_PATHS}
        assert table == set(_operations(spec))


class TestResponsesMatch:
    """Success bodies. The `app` fixture checks every response in the suite; this makes sure each route has one."""

    @pytest.mark.parametrize("url", MARKET_URLS + OTHER_URLS)
    def test_get(self, client, auth_headers, upstream, url):
        assert client.get(url, headers=auth_headers).status_code == 200

    POSTS = {
        "manual-token": ({"access_token": "eyJ.x.y"}, {
            "validate_token": (True, {"dhanClientId": "1"}), "save_manual_token": True}),
        "validate-token": ({"access_token": "eyJ.x.y"}, {"validate_token": (False, {"error": "Invalid"})}),
        "initiate-oauth": (None, {"initiate_oauth_flow": {
            "success": True, "consent_id": "c", "flow_type": "individual", "auth_url": "https://auth.dhan.co/x",
            "instructions": ["1. Open the auth_url in a browser"]}}),
        "complete-oauth": ({"token_id": "t"}, {"complete_oauth_flow": {
            "success": True, "access_token": "eyJ.x.y", "client_id": "1", "client_name": None, "expires_at": None}}),
        "refresh-token": (None, {"force_refresh": {
            "success": True, "method": "oauth_initiated", "message": "m", "auth_url": "https://auth.dhan.co/x"}}),
        "test-renewal": (None, {"renew_token": {
            "success": True, "access_token": "eyJ.x.y", "expires_at": "2026-12-16T01:45:00+00:00"}}),
        "test-notification": (None, {}),
        "send-token-reminder": (None, {"get_status": {"has_token": False, "is_valid": False}}),
    }

    @pytest.mark.parametrize("route", POSTS)
    def test_post(self, client, auth_headers, monkeypatch, route):
        body, results = self.POSTS[route]
        fake = SimpleNamespace(**{name: lambda *args, _result=result: _result for name, result in results.items()})
        monkeypatch.setattr(auth_routes, "token_manager", fake)
        monkeypatch.setattr(auth_routes, "send_test_notification", lambda: True)
        monkeypatch.setattr(auth_routes, "send_token_refresh_reminder", lambda status: True)
        resp = client.post(f"/api/v1/auth/{route}", headers=auth_headers, json=body)
        assert resp.status_code == 200, resp.get_json()
        assert "eyJ.x.y" not in resp.get_data(as_text=True)

    def test_every_operation_has_a_success_case(self, app, spec):
        urls = [("GET", url.split("?")[0]) for url in MARKET_URLS + OTHER_URLS]
        urls += [("POST", f"/api/v1/auth/{route}") for route in self.POSTS]
        adapter = app.url_map.bind("localhost")
        covered = {(method, openapi_path(adapter.match(url, method=method, return_rule=True)[0].rule))
                   for method, url in urls}
        assert covered == set(_operations(spec))

    def test_unhealthy_probes(self, client, auth_headers, monkeypatch):
        monkeypatch.setattr(health_routes, "test_database_connection", lambda: False)
        assert client.get("/health").status_code == 503
        assert client.get("/ready").status_code == 503

        def broken():
            raise RuntimeError("internal-detail-xyz")

        monkeypatch.setattr(health_routes, "test_database_connection", broken)
        monkeypatch.setattr(health_routes, "get_database_stats", broken)
        assert client.get("/health").status_code == 503
        assert client.get("/ready").status_code == 503
        assert client.get("/metrics", headers=auth_headers).status_code == 500

    @pytest.mark.parametrize("change", [
        {"surprise": 1},
        {"cache_hit": "yes"},
        {"data": {"symbol": "NIFTY", "price": "24010.5"}},
        {"data": {"symbol": "NIFTY", "price": 24010.5, "surprise": 1}},
    ])
    def test_the_check_rejects_undocumented_bodies(self, spec, change):
        body = {"success": True, "data": {"symbol": "NIFTY", "price": 24010.5}, "cache_hit": False, "timestamp": 1.5}
        path = "/api/v1/underlying-price/{symbol}"
        check_response(spec, path, "GET", SimpleNamespace(status_code=200, get_json=lambda: body))
        with pytest.raises(AssertionError):
            check_response(spec, path, "GET", SimpleNamespace(status_code=200, get_json=lambda: {**body, **change}))


class TestAccess:
    def test_document_needs_authentication(self, client):
        resp = client.get("/openapi.json")
        assert resp.status_code == 401
        assert "paths" not in resp.get_json()

    def test_docs_sends_the_browser_through_login_and_back(self, client):
        resp = client.get("/docs")
        assert resp.status_code == 302
        login = resp.headers["Location"]
        assert login == "/auth/login?next=/docs"
        assert 'action="/auth/login"' not in client.get(login).get_data(as_text=True)  # would drop ?next

        resp = client.post(login, data={"api_key": TEST_API_KEY})
        assert resp.headers["Location"] == "/docs"
        assert client.get("/docs").status_code == 200
        assert client.get("/openapi.json").status_code == 200
        # The session still does not unlock the API
        assert client.get("/api/v1/auth/status").status_code == 401

    @pytest.mark.parametrize("target", ["https://evil.example", "//evil.example", "/docs/../x", "/docs?x=1"])
    def test_login_redirects_only_to_known_pages(self, client, target):
        resp = client.post("/auth/login", query_string={"next": target}, data={"api_key": TEST_API_KEY})
        assert resp.headers["Location"] == "/auth/manual"

    def test_docs_page_is_locked_down(self, client, auth_headers):
        resp = client.get("/docs", headers=auth_headers)
        page = resp.get_data(as_text=True)
        assert TEST_API_KEY not in page
        for tag in re.findall(r"<(?:script|link)[^>]*https://[^>]*>", page):
            assert re.search(r'integrity="sha384-[A-Za-z0-9+/]{64}"', tag) and 'crossorigin="anonymous"' in tag

        policy = resp.headers["Content-Security-Policy"]
        nonce = re.search(r'<script nonce="([^"]+)"', page).group(1)
        assert f"'nonce-{nonce}'" in policy
        assert "default-src 'none'" in policy and "connect-src 'self'" in policy and "frame-ancestors 'none'" in policy
        assert "unsafe-inline" not in policy.split("script-src")[1].split(";")[0]
        assert nonce not in client.get("/docs", headers=auth_headers).get_data(as_text=True)
