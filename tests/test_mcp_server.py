"""`dhan-gateway-mcp`: MCP tools against a mocked gateway (no network)."""
import json
import tomllib
from pathlib import Path

import anyio
import pytest
import requests
import responses
from mcp.client import Client
from responses import matchers

from dhan_gateway import __version__, mcp_server

GATEWAY = "http://gateway.test:5003"
MCP_API_KEY = "mcp-test-gateway-key-0123456789abcdef"
REPO = Path(__file__).resolve().parent.parent

TOOLS = {
    "get_option_chain", "find_strike_by_delta", "get_expiry_dates", "get_underlying_price",
    "get_ohlc_daily", "get_ohlc_intraday", "get_ohlc_historical", "get_past_option", "get_token_status",
    "get_market_status", "get_market_holidays",
}


def _strike(price):
    return {"strikePrice": float(price), "ce": {"delta": 0.5}, "pe": {"delta": -0.5}}


CHAIN = {"underlying_price": 24010.5, "option_chain": [_strike(p) for p in range(23800, 24300, 50)]}


@pytest.fixture(autouse=True)
def gateway_env(monkeypatch):
    monkeypatch.setenv("DHAN_GATEWAY_URL", GATEWAY + "/")
    monkeypatch.setenv("DHAN_GATEWAY_API_KEY", MCP_API_KEY)
    monkeypatch.delenv("DHAN_GATEWAY_TIMEOUT", raising=False)


@pytest.fixture
def gateway():
    with responses.RequestsMock() as mock:
        yield mock


def _session(action):
    async def run():
        async with Client(mcp_server.mcp) as client:
            return await action(client)
    return anyio.run(run)


async def _value(value):
    return value


def call(name, arguments=None):
    return _session(lambda client: client.call_tool(name, arguments))


def expect(gateway, path, data=None, params=None, status=200, body=None):
    """Register the one gateway call a tool may make: exact path, query and API key header."""
    gateway.get(
        f"{GATEWAY}/api/v1{path}",
        json=body if body is not None else {"success": True, "data": data, "cache_hit": False, "timestamp": 1.0},
        status=status,
        match=[matchers.header_matcher({"X-API-Key": MCP_API_KEY}),
               matchers.query_param_matcher(params or {}, strict_match=True)],
    )


def error_text(result):
    assert result.is_error
    return result.content[0].text


def test_lists_exactly_the_read_only_tools():
    tools = _session(lambda client: client.list_tools()).tools
    assert {tool.name for tool in tools} == TOOLS
    for tool in tools:
        assert tool.annotations.read_only_hint is True, tool.name
        assert tool.description, tool.name


@pytest.mark.parametrize("name, arguments, path, params", [
    ("get_option_chain", {"symbol": "NIFTY"}, "/option-chain/NIFTY", None),
    ("get_option_chain", {"symbol": "nifty", "expiry": "2026-12-29"}, "/option-chain/nifty/2026-12-29", None),
    ("find_strike_by_delta",
     {"symbol": "NIFTY", "expiry": "2026-12-29", "target_delta": 0.3, "option_type": "CE"},
     "/strike-by-delta/NIFTY/2026-12-29/0.3/CE", None),
    ("find_strike_by_delta",
     {"symbol": "SENSEX", "expiry": "2026-12-29", "target_delta": -0.25, "option_type": "PE"},
     "/strike-by-delta/SENSEX/2026-12-29/-0.25/PE", None),
    ("get_expiry_dates", {"symbol": "BANKNIFTY"}, "/expiry-dates/BANKNIFTY", None),
    ("get_underlying_price", {"symbol": "FINNIFTY"}, "/underlying-price/FINNIFTY", None),
    ("get_ohlc_daily", {"symbol": "NIFTY"}, "/ohlc/daily/NIFTY", None),
    ("get_ohlc_daily", {"symbol": "NIFTY", "from_date": "2026-12-01", "to_date": "2026-12-10"},
     "/ohlc/daily/NIFTY", {"from_date": "2026-12-01", "to_date": "2026-12-10"}),
    ("get_ohlc_intraday", {"symbol": "NIFTY", "interval": "5"}, "/ohlc/intraday/NIFTY", {"interval": "5"}),
    ("get_ohlc_intraday", {"symbol": "NIFTY", "interval": "15", "from_date": "2026-12-09", "to_date": "2026-12-10"},
     "/ohlc/intraday/NIFTY", {"interval": "15", "from_date": "2026-12-09", "to_date": "2026-12-10"}),
    ("get_ohlc_historical", {"symbol": "NIFTY", "from_date": "2026-12-01", "to_date": "2026-12-10"},
     "/ohlc/historical/NIFTY/2026-12-01/2026-12-10", {"interval": "daily"}),
    ("get_ohlc_historical",
     {"symbol": "NIFTY", "from_date": "2026-12-01", "to_date": "2026-12-10", "interval": "60"},
     "/ohlc/historical/NIFTY/2026-12-01/2026-12-10", {"interval": "60"}),
    ("get_past_option", {"symbol": "NIFTY", "expiry": "2026-06-30", "strike": 25000, "option_type": "CE"},
     "/past-option/NIFTY/2026-06-30/25000/CE", {"interval": "15"}),
    ("get_past_option", {"symbol": "NIFTY", "expiry": "2026-06-30", "strike": 25000, "option_type": "PE",
                         "from_date": "2026-06-24", "to_date": "2026-06-26", "interval": "60"},
     "/past-option/NIFTY/2026-06-30/25000/PE",
     {"from_date": "2026-06-24", "to_date": "2026-06-26", "interval": "60"}),
    ("get_token_status", None, "/auth/status", None),
    ("get_market_status", None, "/market/status", None),
    ("get_market_status", {"day": "2026-12-25"}, "/market/day/2026-12-25", None),
    ("get_market_holidays", None, "/market/holidays", None),
    ("get_market_holidays", {"year": 2027}, "/market/holidays", {"year": 2027}),
])
def test_tool_calls_its_gateway_endpoint_and_returns_data(gateway, name, arguments, path, params):
    data = {"answer": name}
    expect(gateway, path, data, params)
    result = call(name, arguments)
    assert not result.is_error, result.content
    assert result.structured_content == data


@pytest.mark.parametrize("arguments", [
    {"symbol": "NIFTY/../../metrics"},
    {"symbol": "NIFTY", "expiry": "29-12-2026"},
    {"symbol": "NIFTY", "strikes_around_atm": 0},
])
def test_malformed_arguments_never_reach_the_gateway(gateway, arguments):
    assert call("get_option_chain", arguments).is_error
    assert len(gateway.calls) == 0


def test_strikes_around_atm_trims_the_chain(gateway):
    expect(gateway, "/option-chain/NIFTY", CHAIN)
    data = call("get_option_chain", {"symbol": "NIFTY", "strikes_around_atm": 2}).structured_content
    # 24010.5 is closest to the 24000 strike
    assert [row["strikePrice"] for row in data["option_chain"]] == [23900, 23950, 24000, 24050, 24100]
    assert data["underlying_price"] == 24010.5


def test_strikes_around_atm_near_the_edge_of_the_chain(gateway):
    expect(gateway, "/option-chain/NIFTY", {**CHAIN, "underlying_price": 23790})
    data = call("get_option_chain", {"symbol": "NIFTY", "strikes_around_atm": 2}).structured_content
    assert [row["strikePrice"] for row in data["option_chain"]] == [23800, 23850, 23900]


def test_chain_is_untrimmed_by_default(gateway):
    expect(gateway, "/option-chain/NIFTY", CHAIN)
    assert call("get_option_chain", {"symbol": "NIFTY"}).structured_content == CHAIN


@pytest.mark.parametrize("status, gateway_error, expected", [
    (401, "Unauthorized", "DHAN_GATEWAY_API_KEY"),
    (503, "No valid DhanHQ access token. Renew it and retry.", "no valid DhanHQ access token"),
    (503, "Service Unavailable", "unavailable"),
    (503, None, "unavailable"),
    (400, "Unsupported symbol: NIFTY50", "Unsupported symbol: NIFTY50"),
    (404, "No expiry dates found for NIFTY", "No expiry dates found for NIFTY"),
    (500, "DhanHQ API request failed", "DhanHQ API request failed"),
])
def test_gateway_errors_become_tool_errors(gateway, status, gateway_error, expected):
    expect(gateway, "/expiry-dates/NIFTY", status=status, body={"success": False, "error": gateway_error})
    text = error_text(call("get_expiry_dates", {"symbol": "NIFTY"}))
    assert expected in text
    assert str(status) in text
    assert MCP_API_KEY not in text


def test_generic_503_does_not_blame_the_token(gateway):
    expect(gateway, "/expiry-dates/NIFTY", status=503, body={"success": False, "error": "Service Unavailable"})
    assert "token" not in error_text(call("get_expiry_dates", {"symbol": "NIFTY"}))


@pytest.mark.parametrize("status", [301, 302, 307])
def test_redirects_are_errors_and_are_not_followed(gateway, status):
    gateway.get(f"{GATEWAY}/api/v1/auth/status", status=status,
                headers={"Location": "http://login.test/sso?next=/api/v1/auth/status"})
    text = error_text(call("get_token_status"))
    assert str(status) in text
    assert "DHAN_GATEWAY_URL" in text
    assert "login.test" not in text
    assert len(gateway.calls) == 1


def test_server_reports_the_package_version():
    assert _session(lambda client: _value(client.server_info)).version == __version__


def test_token_status_hides_the_client_id_and_write_endpoint_advice(gateway):
    expect(gateway, "/auth/status", {
        "has_token": False, "is_valid": False, "client_id": "1000000001",
        "recommendations": [
            "Run `dhan-token renew` or POST /api/v1/auth/test-renewal to generate a token",
            "Use /auth/initiate-oauth to start OAuth flow",
            "Use /auth/manual-token to provide token manually",
            "Consider providing new token manually if OAuth fails",
        ],
    })
    result = call("get_token_status")
    assert result.structured_content == {
        "has_token": False, "is_valid": False,
        "recommendations": ["Consider providing new token manually if OAuth fails"],
    }
    assert "1000000001" not in result.content[0].text


@pytest.mark.parametrize("price", [0, None])
def test_strikes_around_atm_without_an_underlying_price_returns_the_full_chain(gateway, price):
    expect(gateway, "/option-chain/NIFTY", {**CHAIN, "underlying_price": price})
    data = call("get_option_chain", {"symbol": "NIFTY", "strikes_around_atm": 2}).structured_content
    assert data["option_chain"] == CHAIN["option_chain"]
    assert "strikes_around_atm was not applied" in data["note"]


@pytest.mark.parametrize("name", ["get_ohlc_daily", "get_ohlc_intraday", "get_ohlc_historical", "get_past_option"])
def test_ohlc_tools_describe_the_candles(name):
    tools = {tool.name: tool for tool in _session(lambda client: client.list_tools()).tools}
    for word in ("timestamp", "epoch seconds", "Asia/Kolkata", "open", "high", "low", "close", "volume"):
        assert word in tools[name].description, word


def test_non_json_error_response(gateway):
    gateway.get(f"{GATEWAY}/api/v1/auth/status", body="<html>Bad Gateway</html>", status=502)
    text = error_text(call("get_token_status"))
    assert "502" in text
    assert "<html>" not in text


def test_unreachable_gateway_does_not_leak_the_request(gateway):
    gateway.get(f"{GATEWAY}/api/v1/auth/status",
                body=requests.ConnectionError(f"refused: {GATEWAY}/api/v1/auth/status?key={MCP_API_KEY}"))
    text = error_text(call("get_token_status"))
    assert "ConnectionError" in text
    assert MCP_API_KEY not in text


def test_timeout_comes_from_the_environment(gateway, monkeypatch):
    monkeypatch.setenv("DHAN_GATEWAY_TIMEOUT", "7.5")
    expect(gateway, "/auth/status", {})
    call("get_token_status")
    assert gateway.calls[0].request.req_kwargs["timeout"] == 7.5


def test_past_options_get_more_time(gateway):
    expect(gateway, "/past-option/NIFTY/2026-06-30/25000/CE", {}, {"interval": "15"})
    call("get_past_option", {"symbol": "NIFTY", "expiry": "2026-06-30", "strike": 25000, "option_type": "CE"})
    assert gateway.calls[0].request.req_kwargs["timeout"] == 180


def test_default_url_and_timeout(monkeypatch):
    monkeypatch.delenv("DHAN_GATEWAY_URL")
    assert mcp_server.settings() == ("http://127.0.0.1:5003", MCP_API_KEY, 30.0)


@pytest.mark.parametrize("env", [
    {"DHAN_GATEWAY_API_KEY": ""},
    {"DHAN_GATEWAY_TIMEOUT": "soon"},
    {"DHAN_GATEWAY_TIMEOUT": "0"},
])
def test_refuses_to_start_on_bad_configuration(monkeypatch, capsys, env):
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(mcp_server.mcp, "run", lambda **kwargs: pytest.fail("server started"))
    assert mcp_server.main([]) == 2
    captured = capsys.readouterr()
    assert next(iter(env)) in captured.err
    assert captured.out == ""
    assert MCP_API_KEY not in captured.err


@pytest.mark.parametrize("argv, expected", [
    ([], {}),
    (["--transport", "streamable-http"], {"transport": "streamable-http", "host": "127.0.0.1", "port": 8000}),
    (["--transport", "streamable-http", "--host", "0.0.0.0", "--port", "9000"],
     {"transport": "streamable-http", "host": "0.0.0.0", "port": 9000}),
])
def test_main_selects_the_transport(monkeypatch, argv, expected):
    started = []
    monkeypatch.setattr(mcp_server.mcp, "run", lambda **kwargs: started.append(kwargs))
    assert mcp_server.main(argv) == 0
    assert started == [expected]


def test_companion_package_and_registry_manifest_are_in_lockstep():
    """`dhan-gateway-mcp` on PyPI owns the command; the MCP registry verifies that package's README."""
    package = REPO / "packages" / "dhan-gateway-mcp"
    project = tomllib.loads((package / "pyproject.toml").read_text())["project"]
    assert project["version"] == __version__
    assert project["dependencies"] == [f"dhan-gateway[mcp]=={__version__}"]
    assert project["scripts"] == {"dhan-gateway-mcp": "dhan_gateway.mcp_server:main"}

    manifest = json.loads((REPO / "server.json").read_text())
    assert manifest["version"] == __version__
    assert manifest["packages"] == [manifest["packages"][0]]
    assert manifest["packages"][0]["identifier"] == project["name"] == "dhan-gateway-mcp"
    assert manifest["packages"][0]["version"] == __version__
    assert manifest["packages"][0]["runtimeHint"] == "uvx"
    assert f"<!-- mcp-name: {manifest['name']} -->\n" in (package / "README.md").read_text()


def test_main_package_does_not_claim_the_command():
    """Two distributions owning one script: uninstalling either would delete it for both."""
    scripts = tomllib.loads((REPO / "pyproject.toml").read_text())["project"]["scripts"]
    assert "dhan-gateway-mcp" not in scripts


class TestDemo:
    def test_made_up_data_says_so_first(self, gateway):
        expect(gateway, "/option-chain/NIFTY", body={"success": True, "demo": True, "data": CHAIN})
        result = json.loads(call("get_option_chain", {"symbol": "NIFTY"}).content[0].text)
        assert list(result)[0] == "demo"
        assert result.pop("demo") == ("Demo mode: made-up data from a gateway without a Dhan account. "
                                      "Tell the user.")
        assert result == CHAIN

    def test_other_results_are_unchanged(self, gateway):
        expect(gateway, "/market/status", data={"is_trading_day": True})
        assert json.loads(call("get_market_status").content[0].text) == {"is_trading_day": True}
