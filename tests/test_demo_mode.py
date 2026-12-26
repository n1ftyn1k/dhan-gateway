"""`dhan-gateway --demo`: the real command, next to the settings of a real gateway."""
import ast
import inspect
import os
import re
import socket
import subprocess
import sys
import time
from collections import namedtuple
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
import requests
from gunicorn import config as gunicorn_config

from dhan_gateway import app as app_module
from dhan_gateway import config as config_module
from dhan_gateway import demo
from dhan_gateway.cache_manager import cache_manager
from dhan_gateway.config import DEMO_API_KEY, DEMO_ENVIRONMENT, Config, ConfigError
from dhan_gateway.dhanhq_client import dhanhq_client
from dhan_gateway.market_calendar import LAST_DAY
from tests.contract import check_response

IST = ZoneInfo("Asia/Kolkata")
COMMAND = Path(sys.executable).with_name("dhan-gateway")
KEY = {"X-API-Key": DEMO_API_KEY}

# What a real installation could have in its .env, some of it broken
REAL_ENV = """
DEMO=1
DHAN_GATEWAY_DEMO=1
DHANHQ_CLIENT_ID=1100000001
DHANHQ_PIN=135790
DHANHQ_TOTP_SECRET=JBSWY3DPEHPK3PXP
DHANHQ_API_KEY=real-api-key
DHANHQ_API_SECRET=real-api-value
DHANHQ_BASE_URL=http://127.0.0.1:1/v2
GATEWAY_API_KEY=real-gateway-key-0123456789abcdefghij
FLASK_SECRET_KEY=real-session-key
DATABASE_URL=sqlite:///./real.db
REDIS_URL=redis://127.0.0.1:1/0
CORS_ORIGINS=https://example.com
NOTIFY_CHANNELS=webhook,telegram,smtp
NOTIFY_WEBHOOK_URL=http://127.0.0.1:1/hook
TELEGRAM_BOT_TOKEN=1:x
TELEGRAM_CHAT_ID=1
SMTP_HOST=127.0.0.1
SMTP_PORT=1
AUTO_RENEWAL_ENABLED=true
AUTO_RENEWAL_TIME=junk
MARKET_EXTRA_HOLIDAYS=junk
MARKET_EXTRA_SESSIONS=junk
INSTRUMENTS_REFRESH=true
RATE_LIMIT_OPTION_CHAIN_SECONDS=0
"""

# Loaded by every Python process of the test server: notes and refuses outgoing connections
BLOCK_NETWORK = """
import os, socket
def refuse(target):
    with open(os.environ["CONNECTION_LOG"], "a") as log:
        print(target, file=log)
    raise ConnectionRefusedError("blocked by the test")
def look_up(host, *args, real=socket.getaddrinfo, **kwargs):
    return real(host, *args, **kwargs) if host == "127.0.0.1" else refuse(host)
socket.getaddrinfo = look_up
socket.socket.connect = socket.socket.connect_ex = lambda self, address: refuse(address)
"""

Server = namedtuple("Server", "url directory process log connections")


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def environment(directory, port):
    return {"PATH": os.environ["PATH"], "HOME": str(directory), "TMPDIR": str(directory / "tmp"),
            "PYTHONPATH": str(directory / "block"), "CONNECTION_LOG": str(directory / "connections"),
            "SERVICE_HOST": "127.0.0.1", "SERVICE_PORT": str(port)}


def start(directory, *arguments, env_file=REAL_ENV):
    """Run the installed command in `directory` and wait until it answers."""
    (directory / "tmp").mkdir()
    (directory / "block").mkdir()
    (directory / "block" / "sitecustomize.py").write_text(BLOCK_NETWORK)
    (directory / ".env").write_text(env_file)
    port, log = free_port(), directory / "log"
    with log.open("w") as output:
        process = subprocess.Popen([COMMAND, *arguments], cwd=directory, env=environment(directory, port),
                                   stdout=output, stderr=subprocess.STDOUT)
    server = Server(f"http://127.0.0.1:{port}", directory, process, log, directory / "connections")
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline and process.poll() is None:
        try:
            requests.get(f"{server.url}/liveness", timeout=2)
            return server
        except (requests.ConnectionError, requests.Timeout):
            time.sleep(0.1)
    stop(server)
    pytest.fail(f"the server did not start:\n{log.read_text()}")


def stop(server):
    server.process.terminate()
    server.process.wait(timeout=20)


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    running = start(tmp_path_factory.mktemp("demo"), "--demo")
    yield running
    stop(running)


@pytest.fixture(scope="module")
def spec(server):
    return requests.get(f"{server.url}/openapi.json", headers=KEY, timeout=10).json()


def get(server, path, **kwargs):
    return requests.get(server.url + path, **{"headers": KEY, "timeout": 30, "allow_redirects": False, **kwargs})


class TestStart:
    def test_banner(self, server):
        log = server.log.read_text()
        assert "DEMO MODE: all prices are made up." in log
        assert DEMO_API_KEY in log
        assert f"{server.url}/docs" in log
        assert "WARNING - Demo mode" in log

    def test_nothing_of_the_real_installation_is_used(self, server):
        health = get(server, "/health").json()
        assert health["status"] == "healthy"
        assert health["components"]["cache"]["backend"] == "memory"
        assert get(server, "/api/v1/auth/status").json()["data"]["auth_method"] == "demo"
        assert not (server.directory / "real.db").exists()
        assert not (server.directory / "data").exists()
        for real in ("real-gateway-key-0123456789abcdefghij", "wrong"):
            assert get(server, "/api/v1/symbols", headers={"X-API-Key": real}).status_code == 401

    def test_the_port_is_checked_first(self, server, tmp_path):
        port = server.url.rpartition(":")[2]
        result = subprocess.run([COMMAND, "--demo"], cwd=tmp_path, env=environment(tmp_path, port),
                                capture_output=True, text=True, timeout=30)
        assert result.returncode == 2
        assert f"port {port} is already in use" in result.stderr
        assert "SERVICE_PORT=5903 dhan-gateway --demo" in result.stderr
        assert "DEMO MODE" not in result.stdout + result.stderr

    def test_the_temporary_database_is_removed_on_exit(self, tmp_path):
        running = start(tmp_path, "--demo", env_file="")
        assert list((tmp_path / "tmp").glob("dhan-gateway-demo-*/demo.db"))
        stop(running)
        assert not list((tmp_path / "tmp").glob("dhan-gateway-demo-*"))

    def test_no_setting_turns_a_real_gateway_into_a_demo(self, tmp_path):
        off = ("AUTO_RENEWAL_ENABLED=true", "INSTRUMENTS_REFRESH=true")  # no background work: it would delay the stop
        lines = [line.replace("true", "false") if line in off else line for line in REAL_ENV.splitlines()]
        running = start(tmp_path, env_file="\n".join(line for line in lines if "junk" not in line))
        try:
            key = {"X-API-Key": "real-gateway-key-0123456789abcdefghij"}
            assert get(running, "/api/v1/option-chain/NIFTY").status_code == 401  # the demo key
            chain = get(running, "/api/v1/option-chain/NIFTY", headers=key)
            assert chain.status_code == 503
            for path in ("/", "/health", "/api/v1/auth/status", "/api/v1/option-chain/NIFTY"):
                assert "demo" not in get(running, path, headers=key).json()
            assert (tmp_path / "real.db").exists()
        finally:
            stop(running)

    def test_a_demo_leaves_the_control_socket_of_a_real_gateway_alone(self, tmp_path):
        """gunicorn 25.1 and newer replaces ~/.gunicorn/gunicorn.ctl, whoever made it."""
        (tmp_path / ".gunicorn").mkdir()
        (tmp_path / ".gunicorn" / "gunicorn.ctl").write_text("the real gateway's")
        stop(start(tmp_path, "--demo"))
        assert (tmp_path / ".gunicorn" / "gunicorn.ctl").read_text() == "the real gateway's"

    def test_older_gunicorn_versions_do_not_get_the_socket_option(self, monkeypatch):
        settings = {name: value for name, value in gunicorn_config.make_settings().items() if "control" not in name}
        monkeypatch.setattr(gunicorn_config, "make_settings", lambda: settings)
        assert "--no-control-socket" not in app_module.gunicorn_args(demo=True)

    def test_unknown_arguments_are_refused(self, monkeypatch):
        monkeypatch.setattr(os, "execvp", lambda *args: pytest.fail("started a server"))
        with pytest.raises(SystemExit) as error:
            app_module.main(["--dmeo"])
        assert error.value.code == 2

    def test_a_normal_start_uses_the_normal_entry_point(self, monkeypatch):
        started = []
        monkeypatch.setattr(os, "execvp", lambda _, arguments: started.extend(arguments))
        app_module.main([])
        assert started[-1] == "dhan_gateway.wsgi:app"


class TestSettings:
    # Harmless in a demo, and useful to change there
    KEPT = {"SERVICE_HOST", "SERVICE_PORT", "SERVICE_NAME", "SERVICE_PUBLIC_URL", "LOG_LEVEL", "TIMEZONE",
            "CACHE_OPTION_CHAIN_TTL", "CACHE_OHLC_TTL", "CACHE_EXPIRY_TTL", "CACHE_UNDERLYING_PRICE_TTL",
            "RATE_LIMIT_SECONDS", "RATE_LIMIT_OPTION_CHAIN_SECONDS", "RATE_LIMIT_OPTION_CHAIN_SCRIPS",
            "RATE_LIMIT_OPTION_CHAIN_SCRIPS_WINDOW", "RATE_LIMIT_DATA_PER_SECOND", "RATE_LIMIT_DATA_PER_DAY",
            "RATE_LIMIT_QUOTE_PER_SECOND", "RATE_LIMIT_OTHER_PER_SECOND"}

    def test_every_setting_is_either_replaced_or_kept(self):
        """A new setting fails here until someone decides whether a demo may read it."""
        readers = {"getenv", "_bool", "_csv", "_number", "_dates", "_sessions"}
        config_class = next(node for node in ast.parse(inspect.getsource(config_module)).body
                            if isinstance(node, ast.ClassDef) and node.name == "Config")
        read = set()
        for node in ast.walk(config_class):
            if isinstance(node, ast.Call) and getattr(node.func, "attr", getattr(node.func, "id", "")) in readers:
                values = [node.args[0], *(k.value for k in node.keywords if k.arg == "fallback_name")]
                read |= {ast.literal_eval(value) for value in values}
        assert len(read) > 40
        assert read == self.KEPT | set(DEMO_ENVIRONMENT)
        assert not self.KEPT & set(DEMO_ENVIRONMENT)

    def test_a_real_gateway_refuses_the_public_demo_key(self, monkeypatch):
        monkeypatch.setattr(Config, "GATEWAY_API_KEY", DEMO_API_KEY)
        with pytest.raises(ConfigError, match="GATEWAY_API_KEY is the public demo key"):
            Config.validate_server_config()


class Answer:
    """A `requests` response with the parts of Flask's that the contract check reads."""

    def __init__(self, response):
        self.status_code = response.status_code
        self.mimetype = response.headers["Content-Type"].partition(";")[0]
        self.is_json = self.mimetype == "application/json"
        self.get_json = response.json
        self.get_data = lambda as_text: response.text


class TestRoutes:
    def test_every_documented_get_route_answers_without_a_network(self, server, spec):
        expiry = get(server, "/api/v1/expiry-dates/NIFTY").json()["data"]["expiry_dates"][1]
        values = {"symbol": "SENSEX", "expiry": expiry, "target_delta": "0.3", "option_type": "CE", "strike": 10000,
                  "from_date": "2026-12-21", "to_date": "2026-12-23", "day": "2026-12-23"}
        checked = 0
        for path, operations in spec["paths"].items():
            if "get" not in operations:
                continue
            symbol = "NIFTY" if "{expiry}" in path else values["symbol"]
            url = path.format(**{**values, "symbol": symbol}) + ("?interval=5" if "/intraday/" in path else "")
            response = get(server, url)
            outdated = path in ("/api/v1/market/status", "/api/v1/market/holidays") and date.today() > LAST_DAY
            assert response.status_code == (404 if outdated else 200), f"{url}: {response.text}"
            check_response(spec, path, "GET", Answer(response))
            checked += 1
        assert checked >= 15
        assert not server.connections.exists(), server.connections.read_text()

    def test_the_shape_of_real_responses_is_unchanged(self, server):
        # Not the nearest expiry: on its last day, delta jumps from strike to strike
        expiry = get(server, "/api/v1/expiry-dates/BANKNIFTY").json()["data"]["expiry_dates"][1]
        chain = get(server, f"/api/v1/option-chain/BANKNIFTY/{expiry}").json()
        assert 19000 < chain["data"]["underlying_price"] < 21000
        assert len(chain["data"]["option_chain"]) == 81
        found = get(server, f"/api/v1/strike-by-delta/BANKNIFTY/{expiry}/0.3/PE").json()["data"]
        assert found["details"]["actual_delta"] == pytest.approx(-0.3, abs=0.1)

    def test_ten_requests_for_one_chain_cost_one_upstream_call(self, server):
        def upstream_calls():
            text = get(server, "/metrics/prometheus").text
            return float(re.search(r'upstream_requests_total\{endpoint="/optionchain",status="200"\} (\S+)', text)[1])

        expiry = get(server, "/api/v1/expiry-dates/FINNIFTY").json()["data"]["expiry_dates"][2]
        before = upstream_calls()
        with ThreadPoolExecutor(10) as pool:
            answers = list(pool.map(lambda _: get(server, f"/api/v1/option-chain/FINNIFTY/{expiry}"), range(10)))
        assert {answer.status_code for answer in answers} == {200}
        assert upstream_calls() == before + 1

    def test_token_actions_are_off(self, server, spec):
        actions = [path for path in spec["paths"] if path.startswith("/api/v1/auth/") and "post" in spec["paths"][path]]
        assert len(actions) == 8
        for path in actions:
            assert requests.post(server.url + path, json={}, timeout=10).status_code == 401
            response = requests.post(server.url + path, json={"access_token": "x"}, headers=KEY, timeout=10)
            assert response.status_code == 403
            assert "no Dhan account" in response.json()["message"]
            check_response(spec, path, "POST", Answer(response))
        for path in ("/auth/manual", "/auth/manual/status.json", "/auth/initiate", "/auth/callback?tokenId=x"):
            assert get(server, path).status_code == 403
            assert get(server, path, headers={}).status_code == (401 if path.endswith(".json") else 302)

    def test_browser_login_leads_to_the_api_docs(self, server):
        assert get(server, "/docs", headers={}).headers["Location"].startswith("/auth/login")
        with requests.Session() as browser:
            login = browser.post(f"{server.url}/auth/login", data={"api_key": DEMO_API_KEY}, timeout=10)
            assert login.url == f"{server.url}/docs"
            assert login.status_code == 200


class TestMarks:
    @pytest.mark.parametrize("path, status", [
        ("/", 200), ("/health", 200), ("/api/v1/auth/status", 200), ("/api/v1/option-chain/NIFTY", 200),
        ("/api/v1/underlying-price/NIFTY", 200), ("/api/v1/expiry-dates/NIFTY", 200), ("/api/v1/ohlc/daily/NIFTY", 200),
        ("/api/v1/option-chain/NOSUCH", 404), ("/api/v1/option-chain/NIFTY/2026-01-01", 500),
        ("/api/v1/ohlc/daily/NIFTY?from_date=junk", 400),
    ])
    def test_made_up_data_is_marked(self, server, path, status):
        response = get(server, path)
        assert response.status_code == status
        assert response.json()["demo"] is True

    @pytest.mark.parametrize("path", ["/api/v1/market/status", "/api/v1/market/holidays", "/api/v1/symbols"])
    def test_real_data_is_not_marked(self, server, path):
        assert "demo" not in get(server, path).json()

    def test_the_api_document_says_so(self, spec):
        assert spec["info"]["title"] == "dhan-gateway (demo: made-up prices)"

    def test_the_document_of_a_real_gateway_keeps_its_title(self, app):
        spec = app.extensions["openapi"]
        assert spec["info"]["title"] == "dhan-gateway"
        for name in ("OptionChainResponse", "OhlcResponse", "TokenStatusResponse", "Error", "Health", "ServiceInfo"):
            assert spec["components"]["schemas"][name]["properties"]["demo"] == {
                "type": "boolean", "description": "Only sent by a demo gateway: the data is made up."}
            assert "demo" not in spec["components"]["schemas"][name]["required"]
        assert "demo" not in spec["components"]["schemas"]["MarketStatusResponse"]["properties"]


@pytest.fixture
def demo_client(monkeypatch):
    """(test client, clock setter): the app in demo mode inside this process."""
    monkeypatch.setattr(Config, "DEMO", True)
    monkeypatch.setattr("dhan_gateway.dhanhq_client.token_manager.get_valid_token", lambda: "demo")
    cache_manager.clear_all_dhanhq()
    app = app_module.create_app(start_scheduler=False)
    yield app.test_client(), lambda *moment: monkeypatch.setattr(demo, "_now", lambda: datetime(*moment, tzinfo=IST))
    cache_manager.clear_all_dhanhq()


class TestClock:
    def test_the_nearest_chain_survives_a_cached_expiry_list(self, demo_client, auth_headers):
        client, set_clock = demo_client
        for moment in ((2026, 12, 29, 15, 29), (2026, 12, 29, 15, 31), (2026, 12, 30, 0, 30)):
            set_clock(*moment)
            cache_manager.clear_pattern("dhanhq:option_chain:*")  # the expiry list stays cached for an hour
            response = client.get("/api/v1/option-chain/NIFTY", headers=auth_headers)
            assert response.status_code == 200
            assert response.get_json()["data"]["expiry"] == "2026-12-29"

    def test_a_day_without_candles_is_an_empty_list(self, demo_client, auth_headers):
        client, set_clock = demo_client
        set_clock(2026, 12, 25, 12, 0)
        response = client.get("/api/v1/ohlc/intraday/NIFTY?interval=5&from_date=2026-12-25&to_date=2026-12-25",
                              headers=auth_headers)
        assert response.status_code == 200
        assert response.get_json()["data"]["data"] == []

    def test_dhan_is_never_called(self, demo_client, monkeypatch):
        monkeypatch.setattr(requests.Session, "request", lambda *a, **k: pytest.fail("called Dhan"))
        assert dhanhq_client._make_request("/optionchain/expirylist", {"UnderlyingScrip": 13})["data"]
