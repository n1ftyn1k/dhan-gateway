"""`dhan-gateway-mcp`: MCP tools against a mocked gateway (no network)."""
import json
from pathlib import Path

import anyio
import pytest
import requests
import responses
from mcp.client import Client
from responses import matchers

from dhan_gateway import mcp_server

GATEWAY = "http://gateway.test:5003"
MCP_API_KEY = "mcp-test-gateway-key-0123456789abcdef"
REPO = Path(__file__).resolve().parent.parent

TOOLS = {
    "get_option_chain", "find_strike_by_delta", "get_expiry_dates", "get_underlying_price",
    "get_ohlc_daily", "get_ohlc_intraday", "get_ohlc_historical", "get_token_status",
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
    ("get_token_status", None, "/auth/status", None),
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


def test_registry_manifest_matches_the_readme_marker():
    """The MCP registry verifies PyPI ownership through `mcp-name:` in the package README."""
    manifest = json.loads((REPO / "server.json").read_text())
    assert f"<!-- mcp-name: {manifest['name']} -->" in (REPO / "README.md").read_text()
    assert manifest["packages"][0]["identifier"] == "dhan-gateway"
