"""Following one option contract through Dhan's data, which is by distance from the market."""
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from dhan_gateway import past_options
from dhan_gateway.cache_manager import cache_manager
from dhan_gateway.dhanhq_client import DhanHQError, dhanhq_client
from dhan_gateway.expiries import CONTRACTS, dhan_label, expiries_from
from dhan_gateway.past_options import past_option

IST = ZoneInfo("Asia/Kolkata")
FAR = "strike too far from the market"
EARLY = "expiry too far away"
MISSING = "no data from Dhan"
UNTRADED = "no trade in Dhan's data"
UNCLEAR = "cannot tell this expiry from others in Dhan's data"


def epoch(text):
    return int(datetime.fromisoformat(text).replace(tzinfo=IST).timestamp())


def clock(candle):
    return datetime.fromtimestamp(candle["timestamp"], IST).strftime("%d %H:%M")


def price(strike, minute):
    """A price that names its strike and minute, so that a mixed-up row shows."""
    return round(strike / 100 + minute % 1440 / 1000, 3)


class Dhan:
    """Answers like Dhan: by position, one day at a time, and only as far as Dhan's data reaches.

    Attributes:
        spot: function from HH:MM to the index.
        opens, close: when the day's data starts and ends.
        spacing: distance between strikes.
        silent: {(day, HH:MM)} without a candle.
        absent: function from (strike, HH:MM) to whether the row is left out for lack of trades, as in old data.
        quiet: function from (strike, HH:MM) to whether the last price is repeated with volume 0, as in new data.
    """

    def __init__(self):
        self.requests = []
        self.spot = lambda clock: 10_000
        self.opens, self.close = "09:15", "15:30"
        self.spacing = 50
        self.silent = set()
        self.absent = self.quiet = lambda strike, clock: False
        self.no_data = set()
        self.fail_at = None

    def __call__(self, symbol, flag, code, offset, option_type, day):
        self.requests.append((flag, code, offset, option_type, day))
        if self.fail_at == len(self.requests):
            raise DhanHQError("API request failed with status 400")
        if day in self.no_data or abs(offset) > (10 if code == 1 or day < "2025-11-26" else 3):
            return []
        rows = []
        start, end = epoch(f"{day}T{self.opens}") // 60, epoch(f"{day}T{self.close}") // 60
        for minute in range(start, end):
            text = datetime.fromtimestamp(minute * 60, IST).strftime("%H:%M")
            if (day, text) in self.silent:
                continue
            spot = self.spot(text)
            strike = float((round(spot / self.spacing) + offset) * self.spacing)
            if self.absent(strike, text):
                continue
            value = price(strike, minute)
            rows.append({"timestamp": minute * 60, "open": value, "high": value + 1, "low": value - 1, "close": value,
                         "volume": 0 if self.quiet(strike, text) else 50, "oi": 1000 + minute - start,
                         "strike": strike, "spot": spot})
        return rows

    @property
    def offsets(self):
        return [offset for _, _, offset, _, _ in self.requests]


@pytest.fixture
def dhan(monkeypatch):
    cache_manager.clear_all_dhanhq()
    fake = Dhan()
    monkeypatch.setattr(dhanhq_client, "get_rolling_option", fake)
    yield fake
    cache_manager.clear_all_dhanhq()


def ask(first="2026-06-24", last=None, *, strike=10_000, option_type="CE", interval=1, expiry="2026-06-30",
        symbol="NIFTY"):
    result, cached = past_option(symbol, date.fromisoformat(expiry), strike, option_type, date.fromisoformat(first),
                                 date.fromisoformat(last or first), interval)
    ask.cached = cached
    return result


class TestFollowing:
    def test_a_quiet_day_takes_one_request(self, dhan):
        result = ask()
        assert dhan.requests == [("WEEK", 1, 0, "CE", "2026-06-24")]
        assert result["count"] == len(result["data"]) == 375
        assert result["gaps"] == []
        assert (clock(result["data"][0]), clock(result["data"][-1])) == ("24 09:15", "24 15:29")

    def test_the_strike_stays_the_same_while_the_market_moves(self, dhan):
        # 9,900 in the morning, then 10,000, then 10,150
        dhan.spot = lambda clock: 9_900 if clock < "11:00" else 10_000 if clock < "13:00" else 10_150
        result = ask()
        assert sorted(dhan.offsets) == [-3, 0, 2]
        assert result["count"] == 375 and result["gaps"] == []
        assert all(candle["open"] == price(10_000, candle["timestamp"] // 60) for candle in result["data"])

    def test_out_of_reach_and_back(self, dhan):
        dhan.spot = lambda clock: 10_550 if "10:00" <= clock < "10:30" or clock == "12:00" else 10_500
        result = ask()
        assert sorted(dhan.offsets) == [-10, 0]
        assert result["count"] == 375 - 31
        assert result["gaps"] == [{"from": "2026-06-24T10:00", "to": "2026-06-24T10:30", "reason": FAR},
                                  {"from": "2026-06-24T12:00", "to": "2026-06-24T12:01", "reason": FAR}]

    def test_never_within_reach(self, dhan):
        result = ask(strike=12_000)
        assert (result["count"], result["data"]) == (0, [])
        assert result["gaps"] == [{"from": "2026-06-24T09:15", "to": "2026-06-24T15:30", "reason": FAR}]
        # The furthest strike shows that strikes are as far apart as assumed
        assert dhan.offsets == [0, 10]

    def test_later_expiries_reached_ten_strikes_until_november_2025(self, dhan):
        assert ask("2025-11-25", expiry="2025-12-09", strike=10_500)["count"] == 375
        assert ask("2025-11-26", expiry="2025-12-09", strike=10_500)["gaps"][0]["reason"] == FAR

    def test_reach_is_three_strikes_before_the_contract_is_the_nearest(self, dhan):
        result = ask("2026-07-07", "2026-07-08", expiry="2026-07-14", strike=10_200)
        assert [request[:2] for request in dhan.requests] == [("WEEK", 2), ("WEEK", 2), ("WEEK", 1), ("WEEK", 1)]
        assert [gap["from"][:10] for gap in result["gaps"]] == ["2026-07-07"]
        assert result["count"] == 375

    def test_days_before_dhan_has_the_expiry(self, dhan):
        result = ask("2026-06-23", "2026-06-24", expiry="2026-07-14")
        assert result["gaps"] == [{"from": "2026-06-23T09:15", "to": "2026-06-23T15:30", "reason": EARLY}]
        assert [request[-1] for request in dhan.requests] == ["2026-06-24"]

    def test_labels_name_the_contract_asked_for(self):
        """The stand-in trusts the labels, so check them against the expiry list."""
        for number, expiry in zip(range(3), expiries_from("NIFTY", date(2026, 6, 24)), strict=False):
            label = dhan_label("NIFTY", expiry.day, date(2026, 6, 24))
            assert (label.flag, label.code) == ("WEEK", number + 1)

    def test_puts(self, dhan):
        ask(option_type="PE")
        assert dhan.requests[0][3] == "PE"


class TestDays:
    def test_weekends_and_holidays_are_not_asked_for(self, dhan):
        # 26 June 2026 is a holiday, followed by a weekend
        result = ask("2026-06-25", "2026-06-29")
        assert [request[-1] for request in dhan.requests] == ["2026-06-25", "2026-06-29"]
        assert result["gaps"] == []

    def test_no_trading_day_at_all(self, dhan):
        result = ask("2026-06-27", "2026-06-28")
        assert (result["count"], result["gaps"], dhan.requests) == (0, [], [])

    def test_options_trade_past_the_index(self, dhan):
        dhan.close = "15:45"
        result = ask("2026-12-23", expiry="2026-12-29")
        assert result["count"] == 390 and result["gaps"] == []
        greeks = {clock(candle): candle["delta"] for candle in result["data"]}
        assert greeks["23 15:29"] is not None and greeks["23 15:30"] is None and greeks["23 15:44"] is None

    def test_expiry_day_ends_when_the_contract_does(self, dhan):
        dhan.close = "15:45"
        result = ask("2026-12-22", expiry="2026-12-22")
        assert result["count"] == 375 and result["gaps"] == []
        assert clock(result["data"][-1]) == "22 15:29"

    @pytest.mark.parametrize("expiry, close, count", [
        ("2026-07-28", "15:30", 375), ("2026-08-04", "15:40", 385), ("2026-12-01", "15:40", 385),
        ("2026-12-08", "15:45", 375)])
    def test_expiry_days_were_as_long_as_others_until_december_2026(self, dhan, expiry, close, count):
        dhan.close = close
        result = ask(expiry, expiry=expiry)
        assert result["count"] == count and result["gaps"] == []
        assert result["data"][373]["volume"] == 50
        assert all(candle["delta"] is None for candle in result["data"][375:])

    def test_closing_trades_when_the_market_moves_in_the_last_second(self, dhan):
        dhan.close = "15:31"
        dhan.spot = lambda clock: 10_050 if clock == "15:30" else 10_000
        last = ask("2023-12-27", expiry="2023-12-28")["data"][-1]
        assert (clock(last), last["volume"], last["spot"]) == ("27 15:29", 100, 10_050)

    def test_closing_trades_belong_to_the_last_candle(self, dhan):
        dhan.close = "15:31"
        result = ask("2023-12-27", expiry="2023-12-28")
        last = result["data"][-1]
        assert result["count"] == 375 and clock(last) == "27 15:29"
        assert last["volume"] == 100
        assert (last["open"], last["close"]) == tuple(
            price(10_000, epoch(f"2023-12-27T{at}") // 60) for at in ("15:29", "15:30"))

    def test_a_special_session_has_its_own_hours(self, dhan):
        # Muhurat trading on 1 November 2024, 18:00 to 19:00, of which Dhan lacks the first minutes
        dhan.opens, dhan.close = "18:12", "19:00"
        result = ask("2024-11-01", expiry="2024-11-07", interval=15)
        assert [clock(candle) for candle in result["data"]] == ["01 18:00", "01 18:15", "01 18:30", "01 18:45"]
        assert result["gaps"] == [{"from": "2024-11-01T18:00", "to": "2024-11-01T18:12", "reason": MISSING}]
        assert result["data"][-1]["delta"] is not None

    def test_a_session_in_two_parts(self, dhan):
        # 2 March 2024: 09:15 to 10:00 and 11:30 to 12:30; Dhan's data goes on in between
        result = ask("2024-03-02", expiry="2024-03-07")
        assert result["count"] == 45 + 60 and result["gaps"] == []
        # The rows stamped 10:00 and 12:30 hold the closing trades
        volumes = {clock(candle): candle["volume"] for candle in result["data"]}
        assert volumes["02 09:58"] == 50 and volumes["02 09:59"] == volumes["02 12:29"] == 100

    def test_hourly_candles_start_with_each_part(self, dhan):
        result = ask("2024-03-02", expiry="2024-03-07", interval=60)
        assert [(clock(candle), candle["volume"]) for candle in result["data"]] == [
            ("02 09:15", 46 * 50), ("02 11:30", 61 * 50)]

    def test_hours_that_are_not_known_yet(self, dhan):
        # The exchanges announce the hours of Muhurat trading on 29 October 2027 shortly before
        assert ask("2027-10-29", expiry="2027-11-02")["gaps"] == [
            {"from": "2027-10-29T00:00", "to": "2027-10-30T00:00", "reason": "trading hours not known"}]
        assert dhan.requests == []

    def test_a_special_session_without_data(self, dhan):
        dhan.no_data = {"2024-11-01"}
        assert ask("2024-11-01", expiry="2024-11-07")["gaps"] == [
            {"from": "2024-11-01T18:00", "to": "2024-11-01T19:00", "reason": MISSING}]


class TestMissingData:
    def test_a_minute_without_candle(self, dhan):
        dhan.silent = {("2026-06-24", "09:15"), ("2026-06-24", "11:07"), ("2026-06-24", "15:29")}
        result = ask()
        assert result["count"] == 372
        assert result["gaps"] == [
            {"from": f"2026-06-24T{start}", "to": f"2026-06-24T{end}", "reason": MISSING}
            for start, end in (("09:15", "09:16"), ("11:07", "11:08"), ("15:29", "15:30"))]

    def test_a_day_without_data_is_a_gap_and_is_asked_again(self, dhan, monkeypatch):
        monkeypatch.setattr(past_options, "_today", lambda: date(2026, 6, 25))
        dhan.no_data = {"2026-06-24"}
        assert ask()["gaps"] == [{"from": "2026-06-24T09:15", "to": "2026-06-24T15:30", "reason": MISSING}]
        dhan.no_data = set()
        assert ask()["count"] == 375

    def test_a_refused_request_fails_the_whole_answer(self, dhan):
        dhan.spot = lambda clock: 9_900 if clock < "11:00" else 10_000
        dhan.fail_at = 4
        with pytest.raises(DhanHQError):
            ask("2026-06-24", "2026-06-25")


class TestThinMarkets:
    def test_the_strike_at_the_money_never_trades(self, dhan):
        dhan.absent = lambda strike, clock: strike == 10_000
        result = ask(strike=10_150)
        assert result["count"] == 375 and result["gaps"] == []

    def test_the_strike_at_the_money_stops_trading(self, dhan):
        dhan.spot = lambda clock: 10_000 if clock < "12:00" else 10_200
        dhan.absent = lambda strike, clock: clock >= "10:00" and strike != 10_150
        result = ask(strike=10_150)
        assert result["count"] == 375 and result["gaps"] == []

    def test_a_short_hole_while_the_market_moves(self, dhan):
        """The contract trades one strike below the market in the only minutes that show neither neighbour."""
        dhan.spot = lambda clock: 10_050 if "11:00" <= clock < "11:03" else 10_000
        dhan.absent = lambda strike, clock: "11:00" <= clock < "11:03" and strike != 10_000
        result = ask()
        assert result["count"] == 375 and result["gaps"] == []
        assert len(dhan.requests) < 6

    def test_a_short_hole_while_the_market_moves_further(self, dhan):
        dhan.spot = lambda clock: 10_150 if "11:00" <= clock < "11:20" else 10_000
        dhan.absent = lambda strike, clock: "11:00" <= clock < "11:20" and strike != 10_000
        result = ask()
        assert result["count"] == 375 and result["gaps"] == []

    def test_strikes_further_apart_than_today(self, dhan):
        # FINNIFTY strikes were 100 apart in early 2022
        dhan.spacing = 100
        dhan.spot = lambda clock: 17_510 if clock < "12:00" else 17_720
        result = ask("2022-02-16", expiry="2022-02-22", symbol="FINNIFTY", strike=17_900)
        assert result["count"] == 375 and result["gaps"] == []
        assert all(candle["open"] == price(17_900, candle["timestamp"] // 60) for candle in result["data"])

    def test_wide_strikes_show_in_the_furthest_position(self, dhan):
        """The market stays near a round strike, so nothing at the money gives the spacing away."""
        dhan.spacing = 100
        dhan.spot = lambda clock: 17_510
        assert ask("2022-02-16", expiry="2022-02-22", symbol="FINNIFTY", strike=18_100)["count"] == 375

    def test_reasons_between_wide_strikes(self, dhan):
        dhan.spacing = 100
        dhan.spot = lambda clock: 17_520 if clock < "12:00" else 16_520
        dhan.quiet = lambda strike, clock: clock >= "11:00"
        dhan.silent = {("2022-02-16", "11:30")}
        gaps = ask("2022-02-16", expiry="2022-02-22", symbol="FINNIFTY", strike=18_100)["gaps"]
        assert [(gap["from"][11:], gap["reason"]) for gap in gaps] == [
            ("11:00", UNTRADED), ("11:30", MISSING), ("11:31", UNTRADED), ("12:00", FAR)]

    def test_wide_strikes_without_the_furthest_positions(self, dhan):
        """Whether 18,100 was within reach is unknown when no strike above 17,700 has a row."""
        dhan.spacing = 100
        dhan.spot = lambda clock: 17_540
        dhan.absent = lambda strike, clock: strike > 17_700
        gaps = ask("2022-02-16", expiry="2022-02-22", symbol="FINNIFTY", strike=18_100)["gaps"]
        assert [gap["reason"] for gap in gaps] == [MISSING]

    def test_wide_strikes_and_an_empty_position(self, dhan):
        """The position to expect with strikes 50 apart is empty; the contract is elsewhere, all day."""
        dhan.spacing = 100
        dhan.spot = lambda clock: 17_510
        dhan.absent = lambda strike, clock: strike > 17_900
        result = ask("2022-02-16", expiry="2022-02-22", symbol="FINNIFTY", strike=17_900)
        assert result["count"] == 375 and result["gaps"] == []

    def test_a_repeated_price_is_not_a_trade(self, dhan):
        dhan.quiet = lambda strike, clock: "10:00" <= clock < "10:12"
        result = ask()
        assert result["count"] == 375 - 12
        assert result["gaps"] == [{"from": "2026-06-24T10:00", "to": "2026-06-24T10:12", "reason": UNTRADED}]

    def test_minutes_without_a_trade_inside_a_candle_are_no_gap(self, dhan):
        dhan.quiet = lambda strike, clock: "10:00" <= clock < "10:12"
        result = ask(interval=5)
        assert result["gaps"] == [{"from": "2026-06-24T10:00", "to": "2026-06-24T10:10", "reason": UNTRADED}]
        candle = next(candle for candle in result["data"] if clock(candle) == "24 10:10")
        assert candle["volume"] == 150 and candle["open"] == price(10_000, epoch("2026-06-24T10:12") // 60)

    def test_minutes_out_of_reach_inside_a_candle_are_a_gap(self, dhan):
        dhan.spot = lambda clock: 10_550 if clock == "12:01" else 10_500
        assert ask(interval=5)["gaps"] == [{"from": "2026-06-24T12:01", "to": "2026-06-24T12:02", "reason": FAR}]


class TestExpiriesDhanMixesUp:
    @pytest.mark.parametrize("symbol, expiry, before, nearest", [
        ("SENSEX", "2026-06-25", "2026-06-18", "2026-06-19"),
        ("FINNIFTY", "2026-06-30", "2026-05-26", "2026-05-27"),
    ])
    def test_only_the_nearest_expiry_is_certain(self, dhan, symbol, expiry, before, nearest):
        """Dhan skips an expiry without trades when it counts, which happens for these two."""
        dhan.spacing = CONTRACTS[symbol].strike_step
        result = ask(before, nearest, expiry=expiry, symbol=symbol)
        assert [(gap["from"][:10], gap["reason"]) for gap in result["gaps"]] == [(before, UNCLEAR)]
        assert {request[-1] for request in dhan.requests} == {nearest}
        assert result["count"] == 375


class TestCandles:
    def test_five_minutes(self, dhan):
        result = ask(interval=5)
        first = result["data"][0]
        minutes = [price(10_000, epoch("2026-06-24T09:15") // 60 + n) for n in range(5)]
        assert result["interval"] == "5 minutes" and result["count"] == 75
        assert first["timestamp"] == epoch("2026-06-24T09:15")
        assert (first["open"], first["close"]) == (minutes[0], minutes[-1])
        assert (first["high"], first["low"]) == (max(minutes) + 1, min(minutes) - 1)
        assert (first["volume"], first["open_interest"], first["spot"]) == (250, 1004, 10_000)

    def test_hours_start_at_the_open(self, dhan):
        assert [clock(candle) for candle in ask(interval=60)["data"]] == [
            "24 09:15", "24 10:15", "24 11:15", "24 12:15", "24 13:15", "24 14:15", "24 15:15"]

    def test_a_candle_over_a_gap_keeps_its_place(self, dhan):
        dhan.silent = {("2026-06-24", "09:15"), ("2026-06-24", "09:16")}
        first = ask(interval=5)["data"][0]
        assert (clock(first), first["volume"]) == ("24 09:15", 150)

    def test_greeks_fit_the_close(self, dhan):
        from dhan_gateway.greeks import black_scholes
        candle = ask(interval=15)["data"][3]
        years = (epoch("2026-06-30T15:30") - epoch("2026-06-24T10:15")) / (365 * 86400)
        option = black_scholes(10_000, 10_000, years, candle["implied_volatility"] / 100).CE
        assert option.price == pytest.approx(candle["close"], abs=0.01)
        assert option.delta == pytest.approx(candle["delta"], abs=1e-4)
        assert option.theta == pytest.approx(candle["theta"], abs=1e-3)

    def test_a_price_below_its_exercise_value_has_no_greeks(self, dhan):
        dhan.spot = lambda clock: 10_300
        candle = ask()["data"][0]
        assert candle["close"] > 0
        assert [candle[name] for name in ("implied_volatility", "delta", "gamma", "theta", "vega")] == [None] * 5


class TestCache:
    def test_a_finished_day_is_fetched_once(self, dhan):
        first = ask("2026-06-24", "2026-06-25")
        assert ask.cached is False
        assert ask("2026-06-24", "2026-06-25") == first and ask.cached is True
        assert ask("2026-06-25", interval=15)["count"] == 25 and ask.cached is True
        assert len(dhan.requests) == 2

    def test_contracts_do_not_share_days(self, dhan):
        ask()
        ask(option_type="PE")
        ask(expiry="2026-07-07")
        assert len(dhan.requests) == 3
        assert ask.cached is False

    def test_strikes_share_what_dhan_sent(self, dhan):
        dhan.spot = lambda clock: 10_000 if clock < "12:00" else 10_100
        for strike in range(9_800, 10_250, 50):
            result = ask(strike=strike)
            assert all(candle["open"] == price(strike, candle["timestamp"] // 60) for candle in result["data"])
        assert len(dhan.requests) == len(set(dhan.requests)) == 11

    def test_nothing_is_remembered_only_once_it_is_final(self, dhan, monkeypatch):
        """Yesterday's data may still arrive; an empty answer about last month stays empty."""
        dhan.no_data = {"2026-06-24"}
        monkeypatch.setattr(past_options, "_today", lambda: date(2026, 6, 25))
        ask()
        asked = len(dhan.requests)
        ask()
        assert len(dhan.requests) == 2 * asked
        monkeypatch.setattr(past_options, "_today", lambda: date(2026, 7, 25))
        ask()
        ask()
        assert len(dhan.requests) == 3 * asked


def test_a_fortnight_spans_new_trading_hours(dhan):
    """Until 31 July 2026 options closed with the index, from 3 August ten minutes later."""
    dhan.close = "15:40"
    result = ask("2026-07-31", "2026-08-03", expiry="2026-08-04")
    per_day = [sum(clock(c)[:2] == day for c in result["data"]) for day in ("31", "03")]
    assert per_day == [375, 385]
    assert result["gaps"] == []
    assert timedelta(minutes=sum(per_day)) == timedelta(minutes=760)
