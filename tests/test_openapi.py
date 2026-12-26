"""The generated OpenAPI document, the /docs page, and their access rules."""
import json
import re
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from flask import Response
from openapi_spec_validator import validate

from dhan_gateway import __version__
from dhan_gateway.cache_manager import cache_manager
from dhan_gateway.dhanhq_client import dhanhq_client
from dhan_gateway.market_calendar import IST
from dhan_gateway.openapi import OPERATIONS, openapi_path
from dhan_gateway.routes import auth as auth_routes
from dhan_gateway.routes import health as health_routes
from dhan_gateway.routes import market as market_routes
from dhan_gateway.routes.docs import SWAGGER_UI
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
    "/api/v1/past-option/NIFTY/2026-12-01/25000/CE",
]
OTHER_URLS = ["/", "/health", "/ready", "/liveness", "/metrics", "/metrics/prometheus", "/api/v1/auth/status",
              "/api/v1/market/status", "/api/v1/market/day/2026-12-25", "/api/v1/market/holidays"]


@pytest.fixture
def spec(client, auth_headers):
    return client.get("/openapi.json", headers=auth_headers).get_json()


@pytest.fixture
def upstream(monkeypatch):
    cache_manager.clear_all_dhanhq()
    monkeypatch.setattr(dhanhq_client, "_make_request", FakeUpstream())
    monkeypatch.setattr(market_routes, "_now", lambda: datetime(2026, 12, 23, 10, 0, tzinfo=IST))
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

    @pytest.mark.parametrize("route,results,status", [
        ("manual-token", {"validate_token": (False, {"error": "Invalid or expired token"})}, 400),
        ("manual-token", {"validate_token": (True, {}), "save_manual_token": False}, 500),
        ("initiate-oauth", {"initiate_oauth_flow": {"success": False, "error": "e"}}, 400),
        ("complete-oauth", {"complete_oauth_flow": {"success": False, "error": "e"}}, 400),
        ("refresh-token", {"force_refresh": {"success": False, "method": "no_oauth_config", "message": "m"}}, 400),
        ("test-renewal", {"renew_token": {"success": False, "terminal": True, "error": "e"}}, 400),
        ("test-renewal", {"renew_token": {"success": False, "terminal": False, "error": "e"}}, 500),
        ("test-notification", {}, 500),
        ("send-token-reminder", {"get_status": {}}, 500),
    ])
    def test_post_failures(self, client, auth_headers, monkeypatch, route, results, status):
        fake = SimpleNamespace(**{name: lambda *args, _result=result: _result for name, result in results.items()})
        monkeypatch.setattr(auth_routes, "token_manager", fake)
        monkeypatch.setattr(auth_routes, "send_test_notification", lambda: False)
        monkeypatch.setattr(auth_routes, "send_token_refresh_reminder", lambda status: False)
        resp = client.post(f"/api/v1/auth/{route}", headers=auth_headers, json=self.POSTS[route][0])
        assert resp.status_code == status

    @pytest.mark.parametrize("route", ["status", *POSTS])
    def test_unexpected_auth_errors(self, client, auth_headers, monkeypatch, route):
        def broken(*args):
            raise RuntimeError("internal-detail-xyz")

        for name in ("token_manager", "send_test_notification", "send_token_refresh_reminder"):
            monkeypatch.setattr(auth_routes, name, broken)  # token_manager.<anything> raises AttributeError
        method, body = ("GET", None) if route == "status" else ("POST", self.POSTS[route][0])
        resp = client.open(f"/api/v1/auth/{route}", method=method, headers=auth_headers, json=body)
        assert resp.status_code == 500
        assert "internal-detail-xyz" not in resp.get_data(as_text=True)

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
        check_response(spec, path, "GET", Response(json.dumps(body), mimetype="application/json"))
        with pytest.raises(AssertionError):
            check_response(spec, path, "GET", Response(json.dumps({**body, **change}), mimetype="application/json"))


class TestRequestsMatch:
    """What the document promises to accept is accepted, and what it rules out is a 400."""

    @staticmethod
    def _query_cases(spec):
        """(url, parameter, documented values, undocumented values) for every constrained query parameter."""
        for url in MARKET_URLS:
            base, _, query = url.partition("?")
            fixed = dict(pair.split("=") for pair in query.split("&") if pair)
            path = next(p for p in spec["paths"] if re.fullmatch(re.sub(r"{\w+}", "[^/]+", p), base))
            for parameter in spec["paths"][path]["get"]["parameters"]:
                schema = parameter["schema"]
                if parameter["in"] != "query" or not (set(schema) & {"enum", "maximum", "format"}):
                    continue
                if "enum" in schema:
                    good, bad = schema["enum"], ["2", "x"]
                elif "maximum" in schema:
                    good, bad = [schema["minimum"], schema["maximum"]], [schema["minimum"] - 1, schema["maximum"] + 1]
                else:
                    good, bad = ["2026-12-01"], ["01-12-2026", "x"]
                yield base, fixed, parameter, good, bad

    def test_query_parameters(self, client, auth_headers, upstream, spec):
        checked = 0
        for base, fixed, parameter, good, bad in self._query_cases(spec):
            name, dates = parameter["name"], {}
            if name in ("from_date", "to_date"):
                dates = {"from_date": "2026-12-01", "to_date": "2026-12-01"}

            def get(params, url=base):
                return client.get(url, headers=auth_headers, query_string=params)

            for value in good:
                assert get({**fixed, **dates, name: value}).status_code == 200, (base, name, value)
            for value in bad:
                assert get({**fixed, **dates, name: value}).status_code == 400, (base, name, value)
            without = get({key: value for key, value in fixed.items() if key != name})
            assert without.status_code == (400 if parameter["required"] else 200), (base, name)
            if "default" in parameter["schema"]:
                explicit = get({**fixed, name: parameter["schema"]["default"]})
                assert without.get_json()["data"] == explicit.get_json()["data"]
            checked += 1
        assert checked == 11

    @pytest.mark.parametrize("option_type", ["CE", "PE"])
    def test_documented_option_types(self, client, auth_headers, upstream, spec, option_type):
        parameters = spec["paths"]["/api/v1/strike-by-delta/{symbol}/{expiry}/{target_delta}/{option_type}"]["get"][
            "parameters"]
        assert next(p for p in parameters if p["name"] == "option_type")["schema"]["enum"] == ["CE", "PE"]
        url = f"/api/v1/strike-by-delta/NIFTY/2026-12-29/0.3/{option_type}"
        assert client.get(url, headers=auth_headers).status_code == 200

    @pytest.mark.parametrize("url", [
        "/api/v1/option-chain/NIFTY/not-a-date",
        "/api/v1/option-chain/NIFTY/29-12-2026",
        "/api/v1/strike-by-delta/NIFTY/2026-13-01/0.3/CE",
    ])
    def test_bad_expiry_is_400_without_an_upstream_call(self, client, auth_headers, monkeypatch, url):
        upstream = FakeUpstream()
        monkeypatch.setattr(dhanhq_client, "_make_request", upstream)
        assert client.get(url, headers=auth_headers).status_code == 400
        assert upstream.calls == []

    @pytest.mark.parametrize("route,field", [
        ("manual-token", "access_token"), ("validate-token", "access_token"), ("complete-oauth", "token_id"),
    ])
    @pytest.mark.parametrize("body", ["", "{", "[]", "[1]", "{}", '{"%s": 123}', '{"%s": ""}'])
    def test_bad_bodies_are_400(self, client, auth_headers, route, field, body):
        resp = client.post(f"/api/v1/auth/{route}", headers=auth_headers, content_type="application/json",
                           data=body.replace("%s", field))
        assert resp.status_code == 400


class TestNullsFromDhan:
    """Dhan may send null where it has no value: it reads as 0, like a missing field."""

    @pytest.fixture
    def nulls(self, monkeypatch):
        cache_manager.clear_all_dhanhq()
        leg = {"greeks": {"delta": 0.3, "gamma": None}, "last_price": None, "oi": None, "security_id": None}
        chain = {"data": {"last_price": None, "oc": {
            "24000.0": {"ce": leg, "pe": None}, "24100.0": {"ce": {"greeks": None}, "pe": {}}}}}
        monkeypatch.setattr(dhanhq_client, "_make_request", lambda endpoint, data=None: (
            {"data": ["2026-12-29"]} if endpoint.endswith("expirylist") else chain))
        yield
        cache_manager.clear_all_dhanhq()

    def test_option_routes_answer(self, client, auth_headers, nulls):
        def data(path):
            resp = client.get(f"/api/v1/{path}", headers=auth_headers)
            assert resp.status_code == 200
            return resp.get_json()["data"]

        chain = data("option-chain/NIFTY")
        assert len(chain["option_chain"]) == 2
        assert (chain["underlying_price"], chain["option_chain"][0]["ce"]["openInterest"]) == (0, 0)
        assert data("underlying-price/NIFTY")["price"] == 0
        assert data("strike-by-delta/NIFTY/2026-12-29/0.3/CE")["details"]["gamma"] == 0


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

        assert "persistAuthorization" not in page  # the key must not end up in localStorage

        nonce = re.search(r'<script nonce="([^"]+)"', page).group(1)
        assert resp.headers["Content-Security-Policy"] == (
            f"default-src 'none'; script-src {SWAGGER_UI} 'nonce-{nonce}'; style-src {SWAGGER_UI} 'unsafe-inline'; "
            "img-src 'self' data:; connect-src 'self'; form-action 'none'; base-uri 'none'; frame-ancestors 'none'")
        assert nonce not in client.get("/docs", headers=auth_headers).get_data(as_text=True)
