"""GET /api/v1/past-option: what it accepts, what it refuses and why."""
from datetime import date

import pytest

from dhan_gateway.dhanhq_client import DhanHQError, dhanhq_client
from dhan_gateway.routes import past_option as route
from tests.test_past_options import dhan as dhan  # the fixture

BASE = "/api/v1/past-option"


@pytest.fixture
def get(client, auth_headers, monkeypatch, dhan):
    monkeypatch.setattr(route, "_today", lambda: date(2026, 12, 26))

    def get(path, **query):
        return client.get(f"{BASE}/{path}", query_string=query, headers=auth_headers)
    return get


def test_answer(get):
    response = get("nifty/2026-06-30/10000/ce", from_date="2026-06-24", to_date="2026-06-25", interval="15")
    body = response.get_json()
    data = body["data"]
    assert response.status_code == 200 and body["cache_hit"] is False
    assert (data["symbol"], data["expiry"], data["strike"], data["option_type"]) == ("NIFTY", "2026-06-30", 10000, "CE")
    assert (data["interval"], data["from_date"], data["to_date"]) == ("15 minutes", "2026-06-24", "2026-06-25")
    assert data["count"] == len(data["data"]) == 50
    assert data["gaps"] == []
    again = get("NIFTY/2026-06-30/10000/CE", from_date="2026-06-24", to_date="2026-06-25")
    assert again.get_json()["cache_hit"] is True and again.get_json()["data"]["interval"] == "5 minutes"


def test_gaps_are_part_of_a_successful_answer(get):
    data = get("NIFTY/2026-06-30/15000/PE", from_date="2026-06-24", to_date="2026-06-24").get_json()["data"]
    assert (data["count"], data["data"], len(data["gaps"])) == (0, [], 1)


@pytest.mark.parametrize("expiry, expected", [
    ("2026-06-30", "2026-06-30"),  # expired: its last day
    ("2026-12-29", "2026-12-24"),  # still trading: the last finished trading day (25 December is a holiday)
])
def test_default_is_the_last_day_with_data(get, expiry, expected):
    data = get(f"NIFTY/{expiry}/10000/CE").get_json()["data"]
    assert (data["from_date"], data["to_date"]) == (expected, expected)


def test_from_date_defaults_to_to_date(get):
    data = get("NIFTY/2026-06-30/10000/CE", to_date="2026-06-24").get_json()["data"]
    assert data["from_date"] == "2026-06-24"


@pytest.mark.parametrize("path, query, words", [
    ("NIFTY/2026-06-25/10000/CE", {}, ["2026-06-23", "2026-06-30"]),
    ("NIFTY/2026-6/10000/CE", {}, ["YYYY-MM-DD"]),
    ("NIFTY/2026-06-30/10020/CE", {}, ["10000", "10050"]),
    ("BANKNIFTY/2026-06-30/20050/CE", {}, ["20000", "20100"]),
    ("NIFTY/2026-06-30/10000.5/CE", {}, ["whole number"]),
    ("NIFTY/2026-06-30/-50/CE", {}, ["whole number"]),
    ("NIFTY/2026-06-30/0/CE", {}, ["whole number"]),
    ("NIFTY/2026-06-30/²/CE", {}, ["whole number"]),
    ("NIFTY/2026-06-30/10000/XX", {}, ["CE", "PE"]),
    ("NIFTY/2026-06-30/10000/CE", {"interval": "25"}, ["1, 5, 15, 60"]),
    ("NIFTY/2026-06-30/10000/CE", {"interval": "daily"}, ["1, 5, 15, 60"]),
    ("NIFTY/2026-06-30/10000/CE", {"to_date": "2026-07-01"}, ["expired", "2026-06-30"]),
    ("NIFTY/2026-12-29/10000/CE", {"to_date": "2026-12-26"}, ["finished", "2026-12-25"]),
    ("NIFTY/2026-06-30/10000/CE", {"from_date": "2026-06-25", "to_date": "2026-06-24"}, ["must not be after"]),
    ("NIFTY/2026-06-30/10000/CE", {"from_date": "2026-06-16", "to_date": "2026-06-30"}, ["14 days"]),
    ("NIFTY/2026-06-30/10000/CE", {"from_date": "junk"}, ["YYYY-MM-DD"]),
    ("NIFTY/2021-12-30/17000/CE", {}, ["2022-01-01"]),
    ("NIFTY/9999-12-28/17000/CE", {}, ["too far ahead"]),
    ("NIFTY/2022-01-06/17000/CE", {"from_date": "2021-12-31", "to_date": "2022-01-06"}, ["2022-01-01"]),
])
def test_refused(get, dhan, path, query, words):
    response = get(path, **query)
    assert response.status_code == 400
    for word in words:
        assert word in response.get_json()["error"]
    assert dhan.requests == []


def test_fourteen_days_are_allowed(get):
    assert get("NIFTY/2026-06-30/10000/CE", from_date="2026-06-17", to_date="2026-06-30").status_code == 200


def test_stocks_are_not_covered(get, monkeypatch):
    monkeypatch.setattr(route, "require_symbol", lambda symbol: "RELIANCE")
    response = get("RELIANCE/2026-06-30/1500/CE")
    assert response.status_code == 400
    assert "NIFTY, BANKNIFTY, FINNIFTY, SENSEX" in response.get_json()["error"]


def test_unknown_symbol(get):
    assert get("NIFTTY/2026-06-30/10000/CE").status_code == 404


def test_two_requests_at_a_time(get, monkeypatch):
    """Two long downloads leave the gateway's other threads to live data."""
    path = "NIFTY/2026-06-30/10000/CE"
    codes = []

    def nested(*args):
        if len(codes) < 3:
            codes.append(None)
            codes.append(get(path, to_date="2026-06-24"))
        return []
    monkeypatch.setattr(dhanhq_client, "get_rolling_option", nested)
    assert get(path, to_date="2026-06-23").status_code == 200
    refused = next(response for response in codes if response and response.status_code != 200)
    assert refused.status_code == 429 and refused.headers["Retry-After"]
    assert "past option" in refused.get_json()["error"]
    assert get(path, to_date="2026-06-23").status_code == 200


def test_an_error_from_dhan_is_an_error(get, monkeypatch):
    def refuse(*args):
        raise DhanHQError("API request failed with status 400")
    monkeypatch.setattr(dhanhq_client, "get_rolling_option", refuse)
    response = get("NIFTY/2026-06-30/10000/CE", to_date="2026-06-24")
    assert response.status_code == 500 and "data" not in response.get_json()

