"""Dhan's past option candles, as the client asks for them and hands them on."""
import pytest

from dhan_gateway.dhanhq_client import DhanHQError, dhanhq_client

SIDE = {"open": [101.0, 102.0], "high": [103.0, 104.0], "low": [99.0, 100.0], "close": [102.0, 103.0],
        "volume": [650, 0], "oi": [1300, 1300], "strike": [10_000.0, 10_050.0], "spot": [10_010.5, 10_030.0],
        "timestamp": [1782790500, 1782790560]}


@pytest.fixture
def dhan(monkeypatch):
    """Set the answer with dhan(answer); the requests made are in dhan.requests."""
    def answer_with(answer):
        def send(endpoint, data=None, **_):
            answer_with.requests.append((endpoint, data))
            return answer
        monkeypatch.setattr(dhanhq_client, "_make_request", send)
    answer_with.requests = []
    return answer_with


def ask(symbol="NIFTY", option_type="CE", offset=0):
    return dhanhq_client.get_rolling_option(symbol, "WEEK", 1, offset, option_type, "2026-06-30")


@pytest.mark.parametrize("symbol, option_type, offset, expected", [
    ("NIFTY", "CE", 0, {"securityId": "13", "exchangeSegment": "NSE_FNO", "strike": "ATM", "drvOptionType": "CALL"}),
    ("NIFTY", "PE", 3, {"strike": "ATM+3", "drvOptionType": "PUT"}),
    ("SENSEX", "CE", -10, {"securityId": "51", "exchangeSegment": "BSE_FNO", "strike": "ATM-10"}),
])
def test_asks_for_one_position_on_one_day(dhan, symbol, option_type, offset, expected):
    dhan({"data": {"ce": SIDE, "pe": SIDE}})
    ask(symbol, option_type, offset)
    [(endpoint, request)] = dhan.requests
    assert endpoint == "/charts/rollingoption"
    assert expected.items() <= request.items()
    assert request["instrument"] == "OPTIDX" and request["interval"] == "1"
    assert (request["expiryFlag"], request["expiryCode"]) == ("WEEK", "1")
    assert request["fromDate"] == request["toDate"] == "2026-06-30"


def test_returns_one_row_per_minute(dhan):
    dhan({"data": {"ce": None, "pe": SIDE}})
    assert ask(option_type="PE") == [
        {"timestamp": 1782790500, "open": 101.0, "high": 103.0, "low": 99.0, "close": 102.0, "volume": 650,
         "oi": 1300, "strike": 10_000.0, "spot": 10_010.5},
        {"timestamp": 1782790560, "open": 102.0, "high": 104.0, "low": 100.0, "close": 103.0, "volume": 0,
         "oi": 1300, "strike": 10_050.0, "spot": 10_030.0}]


def test_nothing_from_dhan_is_an_empty_list(dhan):
    dhan({"data": {"ce": {name: [] for name in ("iv", *SIDE)}, "pe": None}})
    assert ask() == []


@pytest.mark.parametrize("answer", [[], {"status": "failed"}, {"data": {}}, {"data": {"ce": None, "pe": SIDE}},
                                    {"data": {"ce": {}}}, {"data": {"ce": {**SIDE, "timestamp": []}}},
                                    {"data": {"ce": {**SIDE, "close": [1.0]}}},
                                    {"data": {"ce": {k: v for k, v in SIDE.items() if k != "spot"}}}])
def test_an_answer_in_another_shape_is_an_error(dhan, answer):
    dhan(answer)
    with pytest.raises(DhanHQError):
        ask()
