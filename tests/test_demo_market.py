"""The made-up market behind `dhan-gateway --demo`: answers in Dhan's own response format."""
import math
import subprocess
import sys
import time
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from dhan_gateway import demo, greeks

IST = ZoneInfo("Asia/Kolkata")
NIFTY, BANKNIFTY, FINNIFTY, SENSEX = 13, 25, 27, 51
# A Wednesday with an open market; 24 December is a trading day, 25 December a holiday
NOON = datetime(2026, 12, 23, 12, 0, 30, tzinfo=IST)


@pytest.fixture
def at(monkeypatch):
    """Set the demo's clock: at(datetime) or at(2026, 12, 23, 12, 0)."""
    def set_clock(*args):
        now = args[0] if isinstance(args[0], datetime) else datetime(*args, tzinfo=IST)
        monkeypatch.setattr(demo, "_now", lambda: now)
        return now
    set_clock(NOON)
    return set_clock


def expiries(security_id):
    return demo.respond("/optionchain/expirylist", {"UnderlyingScrip": security_id, "UnderlyingSeg": "IDX_I"}).json()[
        "data"]


def chain(expiry, security_id=NIFTY):
    return demo.respond("/optionchain", {"UnderlyingScrip": security_id, "UnderlyingSeg": "IDX_I",
                                         "Expiry": expiry}).json()["data"]


def daily(first, last, security_id=NIFTY):
    """Daily candles; like Dhan's, `last` is exclusive."""
    return demo.respond("/charts/historical", {"securityId": str(security_id), "fromDate": first,
                                               "toDate": last}).json()


def intraday(first, last, interval="1", security_id=NIFTY):
    return demo.respond("/charts/intraday", {"securityId": str(security_id), "interval": interval,
                                             "fromDate": f"{first} 09:15:00", "toDate": f"{last} 15:30:00"}).json()


def epoch(*args):
    return int(datetime(*args, tzinfo=IST).timestamp())


class TestExpiries:
    def test_weekly_index_lists_four_weeklies_and_three_month_ends(self, at):
        # 26 January 2027 is a holiday, so that month-end moves to the 25th
        assert expiries(NIFTY) == ["2026-12-29", "2027-01-05", "2027-01-12", "2027-01-19", "2027-01-25", "2027-02-23"]

    def test_sensex_expires_on_thursdays(self, at):
        assert expiries(SENSEX)[:3] == ["2026-12-24", "2026-12-31", "2027-01-07"]
        assert all(date.fromisoformat(day).weekday() == 3 for day in expiries(SENSEX))

    @pytest.mark.parametrize("security_id", [BANKNIFTY, FINNIFTY])
    def test_the_others_have_month_ends_only(self, at, security_id):
        assert expiries(security_id) == ["2026-12-29", "2027-01-25", "2027-02-23"]

    def test_an_expiry_stays_listed_until_midnight_ist(self, at):
        at(2026, 12, 29, 23, 59)
        assert expiries(NIFTY)[0] == "2026-12-29"
        at(2026, 12, 30, 0, 0)
        assert expiries(NIFTY)[0] == "2027-01-05"

    def test_the_clock_is_ist_on_a_utc_machine(self):
        assert demo._now().utcoffset() == timedelta(hours=5, minutes=30)


class TestCandles:
    @pytest.mark.parametrize("interval", ["5", "15", "25", "60", None])
    def test_every_interval_aggregates_the_one_minute_candles(self, at, interval):
        minutes = intraday("2026-12-22", "2026-12-22")
        candles = daily("2026-12-22", "2026-12-23") if interval is None else intraday("2026-12-22", "2026-12-22",
                                                                                      interval)
        size = 375 if interval is None else int(interval)
        starts = range(0, 375, size)
        assert len(minutes["close"]) == 375
        assert candles["open"] == [minutes["open"][i] for i in starts]
        assert candles["high"] == [max(minutes["high"][i:i + size]) for i in starts]
        assert candles["low"] == [min(minutes["low"][i:i + size]) for i in starts]
        assert candles["close"] == [minutes["close"][i:i + size][-1] for i in starts]
        assert set(candles["volume"]) == {0}

    def test_timestamps(self, at):
        minutes = intraday("2026-12-22", "2026-12-22")
        assert minutes["timestamp"][0] == epoch(2026, 12, 22, 9, 15)
        assert minutes["timestamp"][-1] == epoch(2026, 12, 22, 15, 29)
        assert daily("2026-12-22", "2026-12-23")["timestamp"] == [epoch(2026, 12, 22)]

    def test_high_and_low_enclose_open_and_close(self, at):
        c = intraday("2026-12-22", "2026-12-22")
        for o, h, low, close in zip(c["open"], c["high"], c["low"], c["close"], strict=True):
            assert low <= min(o, close) <= max(o, close) <= h

    def test_daily_end_is_exclusive_and_closed_days_have_no_candle(self, at):
        candles = daily("2026-12-18", "2026-12-23")
        days = [datetime.fromtimestamp(t, IST).date().isoformat() for t in candles["timestamp"]]
        assert days == ["2026-12-18", "2026-12-21", "2026-12-22"]  # 19 and 20 December: a weekend

    def test_nothing_after_the_current_minute(self, at):
        assert intraday("2026-12-23", "2026-12-24")["timestamp"][-1] == epoch(2026, 12, 23, 12, 0)
        assert daily("2026-12-23", "2027-02-01")["timestamp"] == [epoch(2026, 12, 23)]

    @pytest.mark.parametrize("moment, day", [
        ((2026, 12, 25, 12, 0), "2026-12-25"),  # Christmas
        ((2026, 12, 26, 12, 0), "2026-12-26"),  # Saturday
        ((2026, 12, 23, 9, 14), "2026-12-23"),  # before the open
    ])
    def test_no_candles_yet_is_an_empty_list(self, at, moment, day):
        at(*moment)
        assert intraday(day, day) == {name: [] for name in ("open", "high", "low", "close", "volume", "timestamp")}

    def test_a_session_without_announced_hours_has_no_candles(self, at):
        at(2027, 11, 5, 12, 0)
        assert daily("2027-10-29", "2027-10-30")["timestamp"] == []  # Muhurat trading 2027

    def test_a_year_of_daily_candles_is_fast(self, at):
        started = time.process_time()
        assert len(daily("2025-12-24", "2026-12-24")["close"]) > 240
        assert time.process_time() - started < 4  # about 0.5 s; CPU time, so a busy machine does not matter

    def test_a_huge_range_starts_five_years_back(self, at):
        started = time.process_time()
        first = datetime.fromtimestamp(daily("0001-01-01", "2026-12-24")["timestamp"][0], IST).date()
        assert date(2021, 12, 23) <= first <= date(2021, 12, 31)
        assert time.process_time() - started < 20

    def test_outside_the_calendar_every_weekday_trades(self, at):
        at(2029, 3, 6, 12, 0)
        minutes = intraday("2029-03-05", "2029-03-05")["timestamp"]
        assert (minutes[0], minutes[-1]) == (epoch(2029, 3, 5, 9, 15), epoch(2029, 3, 5, 15, 29))
        assert daily("2029-03-03", "2029-03-05")["timestamp"] == []
        assert expiries(NIFTY)[0] == "2029-03-06"


class TestPrice:
    @pytest.mark.parametrize("security_id, base", [(NIFTY, 10000), (BANKNIFTY, 20000), (FINNIFTY, 10000),
                                                   (SENSEX, 30000)])
    def test_stays_near_its_round_base(self, at, security_id, base):
        candles = daily("2023-12-24", "2026-12-24", security_id)
        assert base * 0.95 <= min(candles["low"]) < max(candles["high"]) <= base * 1.05
        assert max(candles["high"]) - min(candles["low"]) > base * 0.03

    def test_the_same_minute_has_the_same_price_in_another_process(self, at):
        request = {"securityId": "13", "interval": "60", "fromDate": "2026-12-22 09:15:00",
                   "toDate": "2026-12-22 15:30:00"}
        code = f"from dhan_gateway import demo; print(demo.respond('/charts/intraday', {request}).json()['close'])"
        other = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
        assert other.stdout.strip() == str(intraday("2026-12-22", "2026-12-22", "60")["close"])

    @pytest.mark.parametrize("moment", [(2026, 12, 23, 12, 0), (2026, 12, 23, 9, 15), (2026, 12, 23, 18, 0)])
    def test_spot_is_the_last_one_minute_close(self, at, moment):
        at(*moment)
        assert chain("2026-12-29")["last_price"] == intraday("2026-12-23", "2026-12-23")["close"][-1]

    @pytest.mark.parametrize("moment", [(2026, 12, 24, 9, 14), (2026, 12, 23, 23, 0), (2026, 12, 24, 0, 1)])
    def test_outside_hours_spot_is_the_last_close(self, at, moment):
        at(*moment)
        assert chain("2026-12-29")["last_price"] == daily("2026-12-23", "2026-12-24")["close"][0]

    def test_spot_moves_from_minute_to_minute(self, at):
        assert len(set(intraday("2026-12-22", "2026-12-22")["close"])) > 300


LEG_FIELDS = {"average_price", "greeks", "implied_volatility", "last_price", "oi", "previous_close_price",
              "previous_oi", "previous_volume", "security_id", "top_ask_price", "top_ask_quantity", "top_bid_price",
              "top_bid_quantity", "volume"}


@pytest.fixture(params=[NIFTY, BANKNIFTY, FINNIFTY, SENSEX])
def every_chain(request, at):
    """[(spot, [(strike, call, put), ...]), ...] of all expiries of one index, strikes ascending."""
    result = []
    for expiry in expiries(request.param):
        data = chain(expiry, request.param)
        result.append((data["last_price"], [(float(k), leg["ce"], leg["pe"]) for k, leg in data["oc"].items()]))
    return result


class TestChain:
    @pytest.mark.parametrize("security_id, step", [(NIFTY, 50), (BANKNIFTY, 100), (FINNIFTY, 50), (SENSEX, 100)])
    def test_forty_strikes_each_side(self, at, security_id, step):
        data = chain("2026-12-24" if security_id == SENSEX else "2026-12-29", security_id)
        strikes = [float(key) for key in data["oc"]]
        assert len(strikes) == 81
        assert {b - a for a, b in zip(strikes, strikes[1:], strict=False)} == {step}
        assert abs(strikes[40] - data["last_price"]) <= step / 2
        assert all(key == f"{float(key):.6f}" for key in data["oc"])

    def test_legs_have_the_fields_dhan_sends(self, at):
        for row in chain("2026-12-29")["oc"].values():
            assert set(row) == {"ce", "pe"}
            for leg in row.values():
                assert set(leg) == LEG_FIELDS
                assert set(leg["greeks"]) == {"delta", "theta", "gamma", "vega"}

    def test_put_call_parity(self, every_chain, at):
        for spot, rows in every_chain[:1]:
            expiry = datetime(2026, 12, 24 if spot > 25000 else 29, 15, 30, tzinfo=IST)
            years = (expiry - NOON.replace(second=0)).total_seconds() / (365 * 86400)
            for strike, call, put in rows:
                parity = spot - strike * math.exp(-greeks.RATE * years)
                if min(call["last_price"], put["last_price"]) > 0.05:  # not lifted to the smallest price
                    assert call["last_price"] - put["last_price"] == pytest.approx(parity, abs=0.15)

    def test_delta_falls_with_the_strike(self, every_chain):
        for _, rows in every_chain:
            for i, sign in ((1, 1), (2, -1)):
                deltas = [row[i]["greeks"]["delta"] for row in rows]
                assert deltas == sorted(deltas, reverse=True)
                assert all(0 <= sign * delta <= 1 for delta in deltas)
            atm = rows[40]
            assert atm[1]["greeks"]["delta"] == pytest.approx(0.5, abs=0.2)

    def test_greeks_have_the_right_sign_and_size(self, every_chain):
        for _, rows in every_chain:
            greeks = rows[40][1]["greeks"]
            assert greeks["gamma"] > 0 and greeks["vega"] > 0 and greeks["theta"] < 0

    def test_vega_is_per_point_and_theta_per_day(self, at):
        # One more day at the same spot changes the price by about theta
        row = list(chain("2027-02-23")["oc"].values())[40]["ce"]
        spot = chain("2027-02-23")["last_price"]
        strike = float(list(chain("2027-02-23")["oc"])[40])
        years = (datetime(2027, 2, 23, 15, 30, tzinfo=IST) - NOON.replace(second=0)).total_seconds() / (365 * 86400)
        iv = row["implied_volatility"] / 100
        price = demo.black_scholes(spot, strike, years, iv)[0].price
        assert demo.black_scholes(spot, strike, years, iv + 0.01)[0].price - price == pytest.approx(
            row["greeks"]["vega"], rel=0.02)
        assert demo.black_scholes(spot, strike, years - 1 / 365, iv)[0].price - price == pytest.approx(
            row["greeks"]["theta"], rel=0.03)

    def test_quotes_enclose_the_last_price_on_the_tick_grid(self, every_chain):
        for _, rows in every_chain:
            for _, *legs in rows:
                for leg in legs:
                    prices = leg["top_bid_price"], leg["last_price"], leg["top_ask_price"]
                    assert 0 <= prices[0] <= prices[1] <= prices[2]
                    assert prices[1] >= 0.05
                    assert all(round(price * 20) == pytest.approx(price * 20) for price in prices)
                    assert min(leg["oi"], leg["volume"], leg["previous_oi"], leg["previous_volume"]) >= 0
                    assert (leg["top_bid_quantity"] > 0) == (leg["top_bid_price"] > 0)

    def test_volatility_has_a_smile_and_a_term_structure(self, every_chain):
        at_the_money = []
        for _, rows in every_chain:
            ivs = [call["implied_volatility"] for _, call, _ in rows]
            assert ivs[0] > ivs[40] < ivs[-1]
            assert 5 < min(ivs) < max(ivs) < 60
            at_the_money.append(ivs[40])
        assert len(set(at_the_money)) == len(at_the_money)

    def test_open_interest_is_largest_near_the_money(self, every_chain):
        for _, rows in every_chain:
            oi = [call["oi"] for _, call, _ in rows]
            assert sum(oi[30:51]) > sum(oi[:30]) + sum(oi[51:])

    def test_yesterday_is_what_the_chain_showed_yesterday(self, at):
        at(2026, 12, 22, 16, 0)
        yesterday = chain("2026-12-29")["oc"]
        at(2026, 12, 23, 9, 20)
        today = chain("2026-12-29")["oc"]
        assert len(today.keys() & yesterday.keys()) > 60
        for strike in today.keys() & yesterday.keys():
            for side in ("ce", "pe"):
                now, before = today[strike][side], yesterday[strike][side]
                assert (now["previous_oi"], now["previous_volume"], now["previous_close_price"]) == (
                    before["oi"], before["volume"], before["last_price"])

    def test_security_ids_are_unique(self, every_chain):
        ids = [leg["security_id"] for _, rows in every_chain for _, *legs in rows for leg in legs]
        assert len(set(ids)) == len(ids)

    def test_an_expired_chain_freezes_and_stays_for_a_week(self, at):
        at(2026, 12, 29, 15, 29)
        assert len(chain("2026-12-29")["oc"]) == 81
        at(2026, 12, 29, 15, 31)
        closed = chain("2026-12-29")
        assert len(closed["oc"]) == 81
        for moment in ((2026, 12, 30, 0, 30), (2026, 12, 31, 12, 0), (2027, 1, 5, 12, 0)):
            at(*moment)
            assert chain("2026-12-29") == closed
        at(2027, 1, 6, 12, 0)
        assert chain("2026-12-29")["oc"] == {}

    @pytest.mark.parametrize("expiry", ["2026-12-30", "2026-12-15", "2030-01-01", "0001-01-01"])
    def test_a_date_that_is_no_expiry_has_an_empty_chain(self, at, expiry):
        assert chain(expiry)["oc"] == {}


def test_other_endpoints_are_not_found():
    response = demo.respond("/orders", None)
    assert response.status_code == 404
    assert response.json() and response.text


class TestPastOptions:
    """The demo's side of /charts/rollingoption; the gateway's own code turns it into one contract."""

    @staticmethod
    def rolling(day, strike="ATM", side="CALL", flag="MONTH", code="1", security_id=NIFTY):
        body = demo.respond("/charts/rollingoption", {
            "securityId": str(security_id), "fromDate": day, "toDate": day, "strike": strike, "drvOptionType": side,
            "expiryFlag": flag, "expiryCode": code}).json()
        return body["data"]["ce" if side == "CALL" else "pe"]

    @pytest.mark.parametrize("day, minutes", [("2026-07-31", 375), ("2026-08-03", 385), ("2026-12-22", 390)])
    def test_a_day_as_long_as_the_real_one(self, at, day, minutes):
        rows = self.rolling(day)
        assert {len(column) for column in rows.values()} == {minutes}
        assert rows["timestamp"][0] == epoch(*map(int, day.split("-")), 9, 15)

    def test_the_strike_follows_the_index(self, at):
        rows, up = self.rolling("2026-12-22"), self.rolling("2026-12-22", "ATM+2")
        assert all(abs(strike - spot) <= 25 for strike, spot in zip(rows["strike"], rows["spot"], strict=True))
        assert [strike + 100 for strike in rows["strike"]] == up["strike"]

    def test_the_index_is_the_one_in_the_candles(self, at):
        rows, candles = self.rolling("2026-12-22"), intraday("2026-12-22", "2026-12-22")
        assert rows["spot"][:375] == candles["close"]
        assert set(rows["spot"][375:]) == {candles["close"][-1]}

    def test_candles_enclose_open_and_close(self, at):
        for side in ("CALL", "PUT"):
            rows = self.rolling("2026-12-22", "ATM-3", side)
            prices = (rows[name] for name in ("open", "high", "low", "close"))
            for opened, high, low, close in zip(*prices, strict=True):
                assert 0.05 <= low <= min(opened, close) <= max(opened, close) <= high

    @pytest.mark.parametrize("strike, code, empty", [
        ("ATM+10", "1", False), ("ATM+11", "1", True), ("ATM-3", "2", False), ("ATM-4", "2", True)])
    def test_reaches_as_far_as_dhan(self, at, strike, code, empty):
        assert (self.rolling("2026-12-22", strike, code=code)["timestamp"] == []) is empty

    def test_later_expiries_reached_further_until_november_2025(self, at):
        assert self.rolling("2025-11-25", "ATM+10", code="2")["timestamp"]
        assert self.rolling("2025-11-26", "ATM+10", code="2")["timestamp"] == []

    @pytest.mark.parametrize("day", ["2026-12-25", "2026-12-24", "2021-12-01"])
    def test_nothing_on_closed_or_unfinished_or_very_old_days(self, at, day):
        rows = self.rolling(day)
        assert rows.keys() == self.rolling("2026-12-22").keys() and not any(rows.values())

    def test_one_contract_through_the_gateway(self, at, monkeypatch):
        from dhan_gateway.dhanhq_client import dhanhq_client
        from dhan_gateway.past_options import past_option
        monkeypatch.setattr(dhanhq_client, "_make_request", lambda endpoint, data: demo.respond(endpoint, data).json())
        strike = round(self.rolling("2026-12-21")["strike"][0])
        result, _ = past_option("NIFTY", date(2026, 12, 22), strike, "CE", date(2026, 12, 21), date(2026, 12, 22), 5)
        assert result["count"] == 78 + 75 and result["gaps"] == []
        early = result["data"][:75]
        assert all(5 < candle["implied_volatility"] < 40 for candle in early)
        assert all(0 < candle["delta"] < 1 for candle in early)
