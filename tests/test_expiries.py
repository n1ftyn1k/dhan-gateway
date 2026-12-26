"""Which option expiries existed, and what Dhan calls them on a given day."""
from datetime import date, timedelta
from itertools import takewhile

import pytest

from dhan_gateway.expiries import CONTRACTS, Label, dhan_label, expiries_from, is_trading_day, nearest_expiries, reach


def day(text):
    return date.fromisoformat(text)


def expiries(symbol, first, last):
    return [f"{e.day}{'*' if e.monthly else ''}"
            for e in takewhile(lambda e: e.day <= day(last), expiries_from(symbol, day(first)))]


class TestExpiries:
    def test_nifty_moved_from_thursdays_to_tuesdays(self):
        assert expiries("NIFTY", "2025-08-21", "2025-09-10") == [
            "2025-08-21", "2025-08-28*", "2025-09-02", "2025-09-09"]

    def test_banknifty_has_no_weekly_expiries_since_november_2024(self):
        assert expiries("BANKNIFTY", "2024-11-01", "2025-01-31") == [
            "2024-11-06", "2024-11-13", "2024-11-27*", "2024-12-24*", "2025-01-30*"]

    def test_the_last_expiry_of_a_month_counts_as_monthly(self):
        """As Dhan counts: the April 2025 monthly was the 24th, then a holiday moved a weekly to the 30th."""
        assert expiries("NIFTY", "2025-04-17", "2025-05-08") == [
            "2025-04-17", "2025-04-24", "2025-04-30*", "2025-05-08"]

    def test_from_the_table_to_the_rule(self):
        assert expiries("NIFTY", "2025-12-30", "2026-01-13") == ["2025-12-30*", "2026-01-06", "2026-01-13"]
        assert expiries("SENSEX", "2025-12-24", "2026-01-08") == ["2025-12-24*", "2026-01-01", "2026-01-08"]
        assert expiries("BANKNIFTY", "2025-12-30", "2026-02-28") == ["2025-12-30*", "2026-01-27*", "2026-02-24*"]

    def test_2026_as_the_exchanges_held_them(self):
        """Every expiry that a holiday moved, from the daily files of NSE and BSE."""
        def moved(symbol):
            return [text for text in expiries(symbol, "2026-01-01", "2026-12-24")
                    if day(text.rstrip("*")).weekday() != CONTRACTS[symbol].weekday]
        assert moved("NIFTY") == ["2026-03-02", "2026-03-30*", "2026-04-13", "2026-10-19", "2026-11-09", "2026-11-23*"]
        assert moved("BANKNIFTY") == moved("FINNIFTY") == ["2026-03-30*", "2026-11-23*"]
        assert moved("SENSEX") == ["2026-01-14", "2026-03-25*", "2026-05-27*"]

    @pytest.mark.parametrize("symbol", CONTRACTS)
    def test_every_expiry_is_a_trading_day_and_every_month_has_one_monthly(self, symbol):
        found = list(takewhile(lambda e: e.day.year < 2028, expiries_from(symbol, day("2023-06-01"))))
        assert all(is_trading_day(e.day) for e in found)
        assert [e.day for e in found] == sorted({e.day for e in found})
        monthlies = [(e.day.year, e.day.month) for e in found if e.monthly]
        assert monthlies == [(year, month) for year in range(2023, 2028) for month in range(1, 13)
                             if (year, month) >= (2023, 6)]

    def test_goes_on_after_the_last_calendar_year(self):
        assert expiries("NIFTY", "2028-02-01", "2028-02-29") == [
            "2028-02-01", "2028-02-08", "2028-02-15", "2028-02-22", "2028-02-29*"]


@pytest.mark.parametrize("text, expected", [
    ("2022-08-15", False), ("2022-08-16", True), ("2024-01-20", True), ("2024-01-21", False), ("2025-10-21", True),
    ("2026-12-25", False), ("2026-12-24", True), ("2028-01-01", False), ("2028-01-03", True)])
def test_trading_days(text, expected):
    assert is_trading_day(day(text)) is expected


class TestDhanLabel:
    @pytest.mark.parametrize("symbol, expiry, on, expected", [
        # The contract keeps the nearest label until the end of its expiry day
        ("NIFTY", "2026-12-22", "2026-12-22", Label("WEEK", 1)),
        ("NIFTY", "2026-12-22", "2026-12-16", Label("WEEK", 1)),
        ("NIFTY", "2026-12-22", "2026-12-15", Label("WEEK", 2)),
        ("NIFTY", "2026-12-22", "2026-12-08", Label("WEEK", 3)),
        ("NIFTY", "2026-12-22", "2026-12-01", None),
        # A monthly contract is the nearest month before it is the nearest week
        ("NIFTY", "2026-12-29", "2026-12-22", Label("MONTH", 1)),
        ("NIFTY", "2026-12-29", "2026-12-23", Label("WEEK", 1)),
        ("NIFTY", "2026-12-29", "2026-11-24", Label("MONTH", 1)),
        ("NIFTY", "2026-12-29", "2026-11-23", Label("MONTH", 2)),
        ("NIFTY", "2026-12-29", "2026-09-30", Label("MONTH", 3)),
        ("NIFTY", "2026-12-29", "2026-09-29", None),
        ("BANKNIFTY", "2026-12-29", "2026-12-24", Label("MONTH", 1)),
        # In September 2025 Dhan's nearest month for SENSEX was the wrong one, its nearest week was right
        ("SENSEX", "2025-09-25", "2025-09-23", Label("WEEK", 1)),
        ("BANKNIFTY", "2024-10-30", "2024-10-28", Label("WEEK", 1)),
        ("BANKNIFTY", "2024-11-27", "2024-11-25", Label("MONTH", 1)),
        # Compared with the exchanges' files: the last expiry of a month has the month label, monthly or not
        ("NIFTY", "2025-04-30", "2025-04-22", Label("MONTH", 1)),
        ("NIFTY", "2025-04-24", "2025-04-22", Label("WEEK", 1)),
        ("NIFTY", "2025-05-29", "2025-04-22", Label("MONTH", 2)),
        ("BANKNIFTY", "2024-01-31", "2024-01-05", Label("MONTH", 1)),
        ("BANKNIFTY", "2024-01-25", "2024-01-05", Label("WEEK", 3)),
        ("SENSEX", "2024-10-31", "2024-10-24", Label("MONTH", 1)),
        # ... from the day it was listed
        ("NIFTY", "2025-04-30", "2025-03-21", Label("MONTH", 2)),
        ("NIFTY", "2025-04-30", "2025-03-20", None),
        ("NIFTY", "2025-04-24", "2025-03-20", Label("MONTH", 2)),
        ("NIFTY", "2025-04-24", "2025-02-19", Label("MONTH", 3)),
        ("BANKNIFTY", "2024-04-24", "2024-03-15", Label("MONTH", 2)),
        # Not an expiry, or already expired
        ("NIFTY", "2026-12-23", "2026-12-22", None),
        ("NIFTY", "2026-12-22", "2026-12-23", None),
    ])
    def test_label(self, symbol, expiry, on, expected):
        assert dhan_label(symbol, day(expiry), day(on)) == expected

    @pytest.mark.parametrize("on, expected", [("2025-11-25", [10, 10, 10]), ("2025-11-26", [10, 10, 3])])
    def test_reach(self, on, expected):
        assert [reach(label, day(on)) for label in (Label("WEEK", 1), Label("MONTH", 1), Label("WEEK", 2))] == expected


@pytest.mark.parametrize("symbol, wrong, expected", [
    ("NIFTY", "2026-12-24", ["2026-12-22", "2026-12-29"]),
    ("BANKNIFTY", "2026-12-15", ["2026-11-23", "2026-12-29"]),
    ("SENSEX", "2023-01-05", ["2023-05-19"]),
])
def test_nearest_expiries(symbol, wrong, expected):
    assert nearest_expiries(symbol, day(wrong)) == [day(text) for text in expected]


def test_a_step_back_never_skips_an_expiry():
    """Starting on any day gives the same list as starting earlier."""
    everything = [e.day for e in takewhile(lambda e: e.day.year < 2027, expiries_from("SENSEX", day("2025-12-01")))]
    start = day("2025-12-01")
    while start.year < 2027 and start <= everything[-1]:
        assert next(expiries_from("SENSEX", start)).day == next(e for e in everything if e >= start)
        start += timedelta(days=1)
