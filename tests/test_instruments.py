"""Instrument master: parser, daily cache, fallback and the routes built on it (no network)."""
from datetime import date
from pathlib import Path

import pytest
import requests

from dhan_gateway import instruments
from dhan_gateway.cache_manager import cache_manager
from dhan_gateway.dhanhq_client import dhanhq_client
from dhan_gateway.instruments import InstrumentMaster, parse

# Real rows from Dhan's detailed scrip master, cut down to a few indices, stocks and one MCX row
FIXTURE = Path(__file__).parent / "fixtures" / "instruments.csv"


class Source:
    """Stands in for the download: counts calls, can fail."""

    def __init__(self):
        self.calls = 0
        self.error = None

    def __call__(self, url):
        self.calls += 1
        if self.error:
            raise self.error
        return FIXTURE.read_text().splitlines()


class Clock:
    def __init__(self, day):
        self.day = day

    def __call__(self):
        return self.day


@pytest.fixture
def source():
    return Source()


@pytest.fixture
def clock():
    return Clock(date(2026, 12, 14))


@pytest.fixture
def master(tmp_path, source, clock):
    return InstrumentMaster("https://example.invalid/list.csv", tmp_path, fetch=source, today=clock)


class TestParser:
    @pytest.mark.parametrize("symbol,expected", [
        ("NIFTY", ("13", "IDX_I", "INDEX")),
        ("BANKNIFTY", ("25", "IDX_I", "INDEX")),
        ("FINNIFTY", ("27", "IDX_I", "INDEX")),
        ("MIDCPNIFTY", ("442", "IDX_I", "INDEX")),
        ("SENSEX", ("51", "IDX_I", "INDEX")),
        ("BANKEX", ("69", "IDX_I", "INDEX")),
        # Stocks: the underlying of the option chain is the NSE equity, not an F&O contract
        ("RELIANCE", ("2885", "NSE_EQ", "EQUITY")),
        ("HDFCBANK", ("1333", "NSE_EQ", "EQUITY")),
        ("M&M", ("2031", "NSE_EQ", "EQUITY")),
        ("BAJAJ-AUTO", ("16669", "NSE_EQ", "EQUITY")),
    ])
    def test_indices_and_stocks_resolve(self, master, symbol, expected):
        assert master.resolve(symbol) == expected

    @pytest.mark.parametrize("alias,symbol", [
        ("nifty", "NIFTY"), ("Nifty 50", "NIFTY"), ("NIFTY50", "NIFTY"), ("nifty bank", "BANKNIFTY"),
        ("Nifty Midcap Select", "MIDCPNIFTY"), ("BSE BANKEX", "BANKEX"), ("SENSEX50", "SNSX50"),
        ("india vix", "INDIA VIX"), ("reliance", "RELIANCE"), ("bajaj_auto", "BAJAJ-AUTO"),
    ])
    def test_lookup_is_case_insensitive_and_knows_aliases(self, master, alias, symbol):
        assert master.lookup(alias).symbol == symbol

    def test_only_indices_and_fno_stocks_are_kept(self, master):
        assert len(master) == 13  # 9 indices + 4 stocks
        for symbol in ("ITBEES", "CRUDEOIL", "NIFTYFPI"):  # no options / MCX / no index row
            assert master.lookup(symbol) is None

    def test_has_options_flag(self, master):
        assert master.lookup("NIFTY").has_options and master.lookup("SNSX50").has_options
        assert not master.lookup("INDIA VIX").has_options

    def test_wrong_file_is_rejected(self):
        with pytest.raises(instruments.InstrumentError):
            parse(["SEM_EXM_EXCH_ID,SEM_SEGMENT", "NSE,I"])
        with pytest.raises(instruments.InstrumentError):
            parse([FIXTURE.read_text().splitlines()[0]])

    def test_suggestions(self, master):
        assert "RELIANCE" in master.suggest("RELIANCEE")
        assert master.suggest("BANK")[:2] == ["BANKEX", "BANKNIFTY"]
        assert master.suggest("ZZZZZZ") == []


class TestDailyCache:
    def test_same_day_downloads_once(self, master, source, tmp_path):
        master.resolve("NIFTY")
        master.resolve("RELIANCE")
        assert source.calls == 1
        assert [p.name for p in tmp_path.iterdir()] == ["instruments-2026-12-14.json"]
        assert (master.source, master.as_of) == ("instrument-master", "2026-12-14")

    def test_restart_on_the_same_day_reads_the_cache(self, master, source, clock, tmp_path):
        master.resolve("NIFTY")
        restarted = InstrumentMaster("https://example.invalid/list.csv", tmp_path, fetch=source, today=clock)
        assert restarted.resolve("RELIANCE") == ("2885", "NSE_EQ", "EQUITY")
        assert source.calls == 1

    def test_new_day_downloads_again_and_drops_the_old_file(self, master, source, clock, tmp_path):
        master.resolve("NIFTY")
        clock.day = date(2026, 12, 15)
        master.resolve("NIFTY")
        assert source.calls == 2
        assert [p.name for p in tmp_path.iterdir()] == ["instruments-2026-12-15.json"]

    def test_failed_refresh_keeps_yesterdays_list_and_backs_off(self, master, source, clock):
        master.resolve("NIFTY")
        clock.day = date(2026, 12, 15)
        source.error = requests.ConnectionError("offline")
        assert master.resolve("RELIANCE") == ("2885", "NSE_EQ", "EQUITY")
        master.resolve("RELIANCE")
        assert source.calls == 2  # one failed attempt, then no retry inside RETRY_SECONDS
        assert master.as_of == "2026-12-14"

    def test_refresh_off_never_downloads_but_uses_an_existing_cache(self, master, source, clock, tmp_path):
        master.resolve("NIFTY")
        clock.day = date(2026, 12, 20)
        offline = InstrumentMaster("https://example.invalid/list.csv", tmp_path, refresh=False,
                                   fetch=source, today=clock)
        assert offline.resolve("RELIANCE") == ("2885", "NSE_EQ", "EQUITY")
        assert source.calls == 1


class TestFallback:
    def test_download_failure_without_cache_uses_the_four_indices(self, master, source, caplog):
        source.error = requests.ConnectionError("offline")
        assert master.resolve("NIFTY") == ("13", "IDX_I", "INDEX")
        assert master.resolve("BANKNIFTY") == ("25", "IDX_I", "INDEX")
        assert master.resolve("SENSEX") == ("51", "IDX_I", "INDEX")
        assert master.resolve("FINNIFTY") == ("27", "IDX_I", "INDEX")
        assert master.resolve("nifty 50") == ("13", "IDX_I", "INDEX")
        assert master.resolve("RELIANCE") is None
        assert master.source == "fallback" and len(master) == 4
        assert "download failed" in caplog.text

    def test_garbage_download_uses_the_fallback(self, tmp_path, clock):
        master = InstrumentMaster("u", tmp_path, fetch=lambda url: ["<html>", "not a csv"], today=clock)
        assert master.resolve("NIFTY") == ("13", "IDX_I", "INDEX")
        assert master.source == "fallback"
        assert list(tmp_path.iterdir()) == []

    def test_recovers_after_the_retry_window(self, master, source, monkeypatch):
        source.error = requests.ConnectionError("offline")
        assert master.resolve("RELIANCE") is None
        source.error = None
        monkeypatch.setattr(instruments, "RETRY_SECONDS", 0)
        master._retry_at = 0
        assert master.resolve("RELIANCE") is not None

    def test_unwritable_cache_dir_still_serves_from_memory(self, tmp_path, source, clock):
        blocker = tmp_path / "file"
        blocker.write_text("")
        master = InstrumentMaster("u", blocker / "data", fetch=source, today=clock)
        assert master.resolve("RELIANCE") == ("2885", "NSE_EQ", "EQUITY")


@pytest.fixture
def loaded(master, monkeypatch):
    """Point the app's routes and client at a master loaded from the fixture."""
    for module in ("dhan_gateway.routes._common", "dhan_gateway.routes.symbols", "dhan_gateway.dhanhq_client"):
        monkeypatch.setattr(f"{module}.instrument_master", master)
    return master


@pytest.fixture
def sent(monkeypatch):
    cache_manager.clear_all_dhanhq()
    calls = []

    def fake(endpoint, data=None, **kwargs):
        calls.append((endpoint, data))
        if endpoint == "/optionchain/expirylist":
            return {"data": ["2026-12-29"]}
        if endpoint == "/optionchain":
            return {"data": {"last_price": 1290.0, "oc": {}}}
        return {"open": [1.0], "high": [2.0], "low": [0.5], "close": [1.5], "volume": [10],
                "timestamp": [1794249000]}

    monkeypatch.setattr(dhanhq_client, "_make_request", fake)
    yield calls
    cache_manager.clear_all_dhanhq()


class TestRoutes:
    def test_stock_option_chain_uses_the_equity_as_underlying(self, client, auth_headers, loaded, sent):
        resp = client.get("/api/v1/expiry-dates/reliance", headers=auth_headers)
        assert resp.get_json()["data"] == {"symbol": "RELIANCE", "expiry_dates": ["2026-12-29"]}
        assert sent == [("/optionchain/expirylist", {"UnderlyingScrip": 2885, "UnderlyingSeg": "NSE_EQ"})]

    def test_index_added_by_the_master_resolves(self, client, auth_headers, loaded, sent):
        assert client.get("/api/v1/expiry-dates/MIDCPNIFTY", headers=auth_headers).status_code == 200
        assert sent[0][1] == {"UnderlyingScrip": 442, "UnderlyingSeg": "IDX_I"}

    def test_stock_candles_use_equity_segment_and_instrument(self, client, auth_headers, loaded, sent):
        daily = client.get("/api/v1/ohlc/daily/HDFCBANK?from_date=2026-12-01&to_date=2026-12-10",
                           headers=auth_headers)
        intraday = client.get("/api/v1/ohlc/intraday/HDFCBANK?interval=5", headers=auth_headers)
        assert daily.status_code == intraday.status_code == 200
        assert [endpoint for endpoint, _ in sent] == ["/charts/historical", "/charts/intraday"]
        for _, data in sent:
            assert (data["securityId"], data["exchangeSegment"], data["instrument"]) == ("1333", "NSE_EQ", "EQUITY")

    def test_alias_is_canonicalised_in_the_response(self, client, auth_headers, loaded, sent):
        resp = client.get("/api/v1/expiry-dates/Nifty%2050", headers=auth_headers)
        assert resp.get_json()["data"]["symbol"] == "NIFTY"

    @pytest.mark.parametrize("path", ["/api/v1/option-chain/RELIANCEE", "/api/v1/ohlc/daily/RELIANCEE"])
    def test_unknown_symbol_is_404_with_suggestions(self, client, auth_headers, loaded, sent, path):
        resp = client.get(path, headers=auth_headers)
        body = resp.get_json()
        assert resp.status_code == 404
        assert set(body) == {"success", "error", "timestamp"} and body["success"] is False
        assert "RELIANCEE" in body["error"] and "Did you mean: RELIANCE?" in body["error"]
        assert "/api/v1/symbols" in body["error"]
        assert sent == []

    def test_unknown_symbol_without_a_close_match(self, client, auth_headers, loaded, sent):
        error = client.get("/api/v1/option-chain/ZZZZZZ", headers=auth_headers).get_json()["error"]
        assert "Did you mean" not in error


class TestSymbolsEndpoint:
    URL = "/api/v1/symbols"

    def test_requires_the_api_key(self, client, loaded):
        assert client.get(self.URL).status_code == 401
        assert client.get(self.URL, headers={"X-API-Key": "wrong"}).status_code == 401

    def test_lists_everything_with_ids_and_segments(self, client, auth_headers, loaded):
        body = client.get(self.URL, headers=auth_headers).get_json()
        data = body["data"]
        assert body["success"] is True
        assert (data["count"], data["source"], data["as_of"]) == (13, "instrument-master", "2026-12-14")
        by_symbol = {row["symbol"]: row for row in data["symbols"]}
        assert by_symbol["RELIANCE"] == {
            "symbol": "RELIANCE", "name": "Reliance Industries", "type": "stock", "exchange": "NSE",
            "security_id": "2885", "segment": "NSE_EQ", "instrument": "EQUITY", "has_options": True,
        }
        assert by_symbol["BANKEX"]["security_id"] == "69" and by_symbol["BANKEX"]["segment"] == "IDX_I"
        # Option-able underlyings come first
        assert [row["has_options"] for row in data["symbols"]] == [True] * 11 + [False] * 2

    def test_prefix_matches_symbol_or_name(self, client, auth_headers, loaded):
        def symbols(query):
            data = client.get(f"{self.URL}?q={query}", headers=auth_headers).get_json()["data"]
            return [row["symbol"] for row in data["symbols"]]

        assert symbols("bank") == ["BANKEX", "BANKNIFTY"]
        assert symbols("nifty") == ["BANKNIFTY", "MIDCPNIFTY", "NIFTY", "NIFTY 100"]
        assert symbols("reli") == ["RELIANCE"]
        assert symbols("zzz") == []

    def test_type_filter(self, client, auth_headers, loaded):
        stocks = client.get(f"{self.URL}?type=stock", headers=auth_headers).get_json()["data"]["symbols"]
        assert [row["symbol"] for row in stocks] == ["BAJAJ-AUTO", "HDFCBANK", "M&M", "RELIANCE"]
        indices = client.get(f"{self.URL}?type=index&q=b", headers=auth_headers).get_json()["data"]["symbols"]
        assert {row["type"] for row in indices} == {"index"} and len(indices) == 3
        assert client.get(f"{self.URL}?type=future", headers=auth_headers).status_code == 400

    def test_limit(self, client, auth_headers, loaded):
        data = client.get(f"{self.URL}?limit=3", headers=auth_headers).get_json()["data"]
        assert data["count"] == 3 and len(data["symbols"]) == 3
        for bad in ("0", "51", "abc"):
            assert client.get(f"{self.URL}?limit={bad}", headers=auth_headers).status_code == 400

    def test_never_returns_more_than_50(self, client, auth_headers, loaded):
        many = [instruments.Instrument(f"SYM{n}", f"Name {n}", "stock", "NSE", str(n), True) for n in range(80)]
        loaded.ensure_current()
        loaded._set(many)
        assert client.get(self.URL, headers=auth_headers).get_json()["data"]["count"] == 50

    def test_fallback_lists_the_four_indices(self, client, auth_headers):
        data = client.get(self.URL, headers=auth_headers).get_json()["data"]
        assert data["source"] == "fallback" and data["count"] == 4
