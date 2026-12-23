"""The NSE/BSE market calendar: trading days, holidays, special sessions and session hours."""
import os
import subprocess
import sys
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from dhan_gateway import market_calendar
from dhan_gateway.config import Config
from dhan_gateway.routes import market as market_routes

IST = ZoneInfo("Asia/Kolkata")

# https://www.bseindia.com/static/markets/marketinfo/listholi (2026) and BSE notice 20261222-8 (2027)
WEEKDAY_HOLIDAYS = {
    2026: ["01-15", "01-26", "03-03", "03-26", "03-31", "04-03", "04-14", "05-01", "05-28", "06-26", "09-14",
           "10-02", "10-20", "11-10", "11-24", "12-25"],
    2027: ["01-26", "03-10", "03-22", "03-26", "04-14", "04-15", "04-19", "05-17", "06-16", "10-29"],
}


@pytest.fixture
def get(client, auth_headers):
    def get(path, status=200):
        response = client.get(f"/api/v1/market/{path}", headers=auth_headers)
        body = response.get_json()
        assert response.status_code == status, body
        return body["data"] if status == 200 else body["error"]
    return get


@pytest.fixture
def clock(monkeypatch):
    """Set the time the routes see, given in IST."""
    def set_to(text):
        now = datetime.fromisoformat(text).replace(tzinfo=IST)
        monkeypatch.setattr(market_routes, "_now", lambda: now)
    return set_to


class TestHolidays:
    @pytest.mark.parametrize("year", WEEKDAY_HOLIDAYS)
    def test_match_the_exchange_list(self, get, year):
        data = get(f"holidays?year={year}")
        assert data["year"] == year
        assert [h["date"] for h in data["holidays"]] == [f"{year}-{day}" for day in WEEKDAY_HOLIDAYS[year]]
        assert all(h["description"] for h in data["holidays"])

    def test_are_all_weekdays(self):
        assert [day for day in market_calendar.HOLIDAYS if day.weekday() >= 5] == []

    def test_default_to_the_current_year_in_india(self, get, clock):
        clock("2027-01-01T00:10:00")
        assert get("holidays")["year"] == 2027

    def test_list_the_special_sessions(self, get):
        assert get("holidays?year=2026")["special_sessions"] == [
            {"date": "2026-02-01", "description": "Union Budget",
             "equity": {"open": "09:15", "close": "15:30"}, "derivatives": {"open": "09:15", "close": "15:30"}},
            {"date": "2026-11-08", "description": "Diwali Muhurat trading",
             "equity": {"open": "14:20", "close": "15:30"}, "derivatives": {"open": "14:20", "close": "15:40"}},
        ]

    @pytest.mark.parametrize("year", ["2025", "2028"])
    def test_unknown_year_is_an_error_not_an_empty_list(self, get, year):
        assert "2026 to 2027" in get(f"holidays?year={year}", 404)

    def test_year_must_be_a_number(self, get):
        assert "year" in get("holidays?year=next", 400)


class TestDay:
    def test_regular_day(self, get):
        assert get("day/2026-12-23") == {
            "date": "2026-12-23", "is_trading_day": True, "description": None,
            "equity": {"open": "09:15", "close": "15:30"}, "derivatives": {"open": "09:15", "close": "15:45"},
            "previous_trading_day": "2026-12-22", "next_trading_day": "2026-12-24",
        }

    def test_holiday(self, get):
        assert get("day/2026-12-25") == {
            "date": "2026-12-25", "is_trading_day": False, "description": "Christmas",
            "equity": {"open": None, "close": None}, "derivatives": {"open": None, "close": None},
            "previous_trading_day": "2026-12-24", "next_trading_day": "2026-12-28",
        }

    def test_weekend(self, get):
        day = get("day/2026-12-26")
        assert (day["is_trading_day"], day["description"]) == (False, "Weekend")

    @pytest.mark.parametrize("day, close", [
        ("2026-07-31", "15:30"), ("2026-08-03", "15:40"), ("2026-12-04", "15:40"), ("2026-12-07", "15:45"),
        ("2027-06-01", "15:45"),
    ])
    def test_derivatives_hours_follow_the_2026_changes(self, get, day, close):
        assert get(f"day/{day}")["derivatives"] == {"open": "09:15", "close": close}
        assert get(f"day/{day}")["equity"] == {"open": "09:15", "close": "15:30"}

    def test_a_sunday_session_is_a_trading_day(self, get):
        assert get("day/2026-02-01")["is_trading_day"] is True
        assert get("day/2026-01-30")["next_trading_day"] == "2026-02-01"

    def test_consecutive_holidays_are_skipped(self, get):
        assert get("day/2027-04-13")["next_trading_day"] == "2027-04-16"

    def test_muhurat_session_without_published_hours(self, get):
        day = get("day/2027-10-29")
        assert day["is_trading_day"] is True
        assert day["description"] == "Diwali Muhurat trading"
        assert day["derivatives"] == {"open": None, "close": None}

    def test_neighbours_across_the_year_end(self, get):
        assert get("day/2026-12-31")["next_trading_day"] == "2027-01-01"

    def test_neighbours_outside_the_calendar_are_null(self, get):
        assert get("day/2026-01-01")["previous_trading_day"] is None
        assert get("day/2027-12-31")["next_trading_day"] is None
        assert get("day/2026-01-02")["previous_trading_day"] == "2026-01-01"
        assert get("day/2027-12-30")["next_trading_day"] == "2027-12-31"

    def test_date_outside_the_calendar(self, get):
        assert "2026 to 2027" in get("day/2028-01-03", 404)

    def test_malformed_date(self, get):
        assert "YYYY-MM-DD" in get("day/25-12-2026", 400)


class TestStatus:
    @pytest.mark.parametrize("now, equity, derivatives", [
        ("2026-12-23T09:14:59", False, False),
        ("2026-12-23T09:15:00", True, True),
        ("2026-12-23T15:29:59", True, True),
        ("2026-12-23T15:30:00", False, True),
        ("2026-12-23T15:45:00", False, False),
        ("2026-12-25T11:00:00", False, False),
        ("2026-12-26T11:00:00", False, False),
        ("2026-11-08T11:00:00", False, False),
        ("2026-11-08T14:30:00", True, True),
    ])
    def test_open_or_closed(self, get, clock, now, equity, derivatives):
        clock(now)
        status = get("status")
        assert (status["equity_open"], status["derivatives_open"]) == (equity, derivatives)
        assert status["as_of"] == f"{now}+05:30"
        assert status["date"] == now[:10]

    def test_open_is_unknown_on_a_day_without_published_hours(self, get, clock):
        clock("2027-10-29T18:30:00")
        status = get("status")
        assert (status["equity_open"], status["derivatives_open"]) == (None, None)

    def test_uses_indian_time_whatever_the_configured_timezone(self, monkeypatch):
        monkeypatch.setattr(Config, "TIMEZONE", "America/New_York")
        assert market_routes._now().utcoffset() == timedelta(hours=5, minutes=30)
        assert abs(market_routes._now() - datetime.now(timezone.utc)) < timedelta(seconds=5)

    def test_after_the_last_known_year(self, get, clock):
        clock("2028-01-03T10:00:00")
        assert "pgrade" in get("status", 404)

    def test_needs_no_dhan_token(self, get, clock, monkeypatch):
        from dhan_gateway.dhanhq_client import dhanhq_client
        monkeypatch.setattr(dhanhq_client, "_make_request", lambda *a, **k: pytest.fail("called Dhan"))
        clock("2026-12-23T10:00:00")
        assert get("status")["equity_open"] is True


class TestSettings:
    def test_extra_holiday(self, get, monkeypatch):
        monkeypatch.setattr(Config, "MARKET_EXTRA_HOLIDAYS", {date(2027, 5, 20)})
        assert get("day/2027-05-20")["is_trading_day"] is False
        assert "MARKET_EXTRA_HOLIDAYS" in get("day/2027-05-20")["description"]
        assert get("day/2027-05-19")["next_trading_day"] == "2027-05-21"
        assert "2027-05-20" in [h["date"] for h in get("holidays?year=2027")["holidays"]]

    def test_extra_session_sets_the_hours_and_keeps_the_name(self, get, clock, monkeypatch):
        monkeypatch.setattr(Config, "MARKET_EXTRA_SESSIONS", {date(2027, 10, 29): ("18:00", "19:15", "19:25")})
        clock("2027-10-29T18:30:00")
        status = get("status")
        assert status["description"] == "Diwali Muhurat trading"
        assert status["equity"] == {"open": "18:00", "close": "19:15"}
        assert status["derivatives"] == {"open": "18:00", "close": "19:25"}
        assert status["derivatives_open"] is True

    def test_extra_session_on_a_weekend(self, get, monkeypatch):
        monkeypatch.setattr(Config, "MARKET_EXTRA_SESSIONS", {date(2027, 2, 6): ("09:15", "12:30", "12:30")})
        assert get("day/2027-02-06")["is_trading_day"] is True
        assert get("day/2027-02-05")["next_trading_day"] == "2027-02-06"
        assert "2027-02-06" in [s["date"] for s in get("holidays?year=2027")["special_sessions"]]

    @pytest.mark.parametrize("day", ["2026-12-25", "2026-12-23"])
    def test_extra_session_replaces_a_holiday_or_a_regular_day(self, get, monkeypatch, day):
        monkeypatch.setattr(Config, "MARKET_EXTRA_SESSIONS", {date.fromisoformat(day): ("10:00", "11:00", "11:30")})
        assert get(f"day/{day}")["equity"] == {"open": "10:00", "close": "11:00"}

    def test_extra_session_wins_over_an_extra_holiday(self, get, monkeypatch):
        monkeypatch.setattr(Config, "MARKET_EXTRA_HOLIDAYS", {date(2027, 5, 20)})
        monkeypatch.setattr(Config, "MARKET_EXTRA_SESSIONS", {date(2027, 5, 20): ("10:00", "11:00", "11:00")})
        assert get("day/2027-05-20")["is_trading_day"] is True
        assert "2027-05-20" not in [h["date"] for h in get("holidays?year=2027")["holidays"]]

    def test_moved_holiday(self, get, monkeypatch):
        monkeypatch.setattr(Config, "MARKET_EXTRA_HOLIDAYS", {date(2027, 5, 18)})
        monkeypatch.setattr(Config, "MARKET_EXTRA_SESSIONS", {date(2027, 5, 17): ("09:15", "15:30", "15:45")})
        assert get("day/2027-05-17")["derivatives"] == {"open": "09:15", "close": "15:45"}
        in_may = [h["date"] for h in get("holidays?year=2027")["holidays"] if h["date"].startswith("2027-05")]
        assert in_may == ["2027-05-18"]

    def test_extra_holiday_cancels_a_special_session(self, get, monkeypatch):
        monkeypatch.setattr(Config, "MARKET_EXTRA_HOLIDAYS", {date(2026, 11, 8)})
        assert get("day/2026-11-08")["is_trading_day"] is False
        data = get("holidays?year=2026")
        assert [s["date"] for s in data["special_sessions"]] == ["2026-02-01"]
        assert "2026-11-08" not in [h["date"] for h in data["holidays"]], "it was a Sunday anyway"

    def test_dates_outside_the_calendar_are_reported(self, monkeypatch, caplog):
        from dhan_gateway.app import create_app
        monkeypatch.setattr(Config, "MARKET_EXTRA_HOLIDAYS", {date(2072, 5, 20), date(2027, 5, 20)})
        create_app(start_scheduler=False)
        warning, = [r.getMessage() for r in caplog.records if "MARKET_EXTRA" in r.getMessage()]
        assert "2072-05-20" in warning
        assert "2027-05-20" not in warning

    @staticmethod
    def _config(**env):
        code = ("from dhan_gateway.config import Config as C\n"
                "print(sorted(C.MARKET_EXTRA_HOLIDAYS), C.MARKET_EXTRA_SESSIONS)\n"
                "try:\n    C.validate_server_config()\nexcept Exception as e:\n    print(e)\n")
        result = subprocess.run([sys.executable, "-c", code], env={**os.environ, **env}, capture_output=True, text=True)
        assert result.returncode == 0, result.stderr
        return result.stdout

    def test_are_read_from_the_environment(self):
        output = self._config(MARKET_EXTRA_HOLIDAYS="2027-05-20, 2027-06-01",
                              MARKET_EXTRA_SESSIONS="2027-10-29 18:00-19:15/19:25, 2027-02-06 09:15-12:30")
        assert output == ("[datetime.date(2027, 5, 20), datetime.date(2027, 6, 1)] "
                          "{datetime.date(2027, 10, 29): ('18:00', '19:15', '19:25'), "
                          "datetime.date(2027, 2, 6): ('09:15', '12:30', '12:30')}\n")

    @pytest.mark.parametrize("name, value", [
        ("MARKET_EXTRA_HOLIDAYS", "20-05-2027"),
        ("MARKET_EXTRA_HOLIDAYS", "2027-5-20"),
        ("MARKET_EXTRA_HOLIDAYS", "2027-02-30"),
        ("MARKET_EXTRA_SESSIONS", "2027-10-29"),
        ("MARKET_EXTRA_SESSIONS", "2027-10-29 6:00-7:15"),
        ("MARKET_EXTRA_SESSIONS", "2027-10-29 19:15-18:00"),
        ("MARKET_EXTRA_SESSIONS", "2027-10-29 18:00-25:00"),
        ("MARKET_EXTRA_SESSIONS", "2027-10-29 18:00-19:15/17:00"),
        ("MARKET_EXTRA_SESSIONS", "2027-03-06 09:15-10:00,2027-03-06 11:30-12:30"),
    ])
    def test_malformed_values_stop_the_server(self, name, value):
        output = self._config(**{name: value})
        assert "Refusing to start" in output
        assert name in output
