"""Instrument master: parser, daily cache, fallback and the routes built on it (no network)."""
import threading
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
        self.published = None

    def __call__(self, url):
        self.calls += 1
        if self.error:
            raise self.error
        return FIXTURE.read_text().splitlines(), self.published


class Clock:
    def __init__(self, day):
        self.day = day

    def __call__(self):
        return self.day


@pytest.fixture(autouse=True)
def small_lists_are_plausible(monkeypatch):
    """The fixture has 9 indices; the real threshold is tested in TestParser."""
    monkeypatch.setattr(instruments, "MIN_INDICES", 5)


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

    def test_too_few_indices_is_rejected(self, monkeypatch):
        monkeypatch.undo()
        assert instruments.MIN_INDICES == 20
        with pytest.raises(instruments.InstrumentError, match="only 9 index rows"):
            parse(FIXTURE.read_text().splitlines())

    def test_no_stocks_is_rejected(self):
        without_stock_options = [line for line in FIXTURE.read_text().splitlines() if ",OPTSTK," not in line]
        with pytest.raises(instruments.InstrumentError, match="no F&O stocks"):
            parse(without_stock_options)

    def test_short_rows_are_skipped(self):
        lines = FIXTURE.read_text().splitlines()
        assert len(parse(lines[:5] + ["NSE,I,13", "", "x"] + lines[5:])) == 13

    def test_stock_without_an_equity_row_is_skipped(self):
        lines = [line for line in FIXTURE.read_text().splitlines() if not line.startswith("NSE,E,1333,")]
        symbols = {instrument.symbol for instrument in parse(lines)}
        assert "HDFCBANK" not in symbols and "RELIANCE" in symbols

    def test_stock_listed_only_on_bse_resolves_there(self):
        lines = [line for line in FIXTURE.read_text().splitlines() if not line.startswith("NSE,E,2885,")]
        reliance = next(instrument for instrument in parse(lines) if instrument.symbol == "RELIANCE")
        assert (reliance.security_id, reliance.segment) == ("500325", "BSE_EQ")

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
        master = InstrumentMaster("u", tmp_path, fetch=lambda url: (["<html>", "not a csv"], None), today=clock)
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

    def test_failed_cache_write_leaves_no_tmp_file(self, master, tmp_path, monkeypatch):
        def fail(fd):
            raise OSError("disk full")

        monkeypatch.setattr(instruments.os, "fsync", fail)
        assert master.resolve("RELIANCE") == ("2885", "NSE_EQ", "EQUITY")
        assert list(tmp_path.iterdir()) == []

    def test_plausibility_failure_is_not_cached(self, master, tmp_path, monkeypatch):
        monkeypatch.setattr(instruments, "MIN_INDICES", 20)
        assert master.resolve("RELIANCE") is None
        assert master.source == "fallback" and list(tmp_path.iterdir()) == []


class TestPublishDate:
    def test_as_of_is_the_publish_date(self, master, source, clock, tmp_path):
        source.published = date(2026, 12, 14)
        master.resolve("NIFTY")
        assert master.as_of == "2026-12-14"
        source.published = None
        clock.day = date(2026, 12, 15)
        master.resolve("NIFTY")
        assert master.as_of == "2026-12-15"  # no Last-Modified: the download date

    def test_stale_file_is_used_but_checked_once_more_later(self, master, source, tmp_path, monkeypatch):
        source.published = date(2026, 12, 12)  # a Saturday file on Monday
        assert master.resolve("RELIANCE") == ("2885", "NSE_EQ", "EQUITY")
        assert master.as_of == "2026-12-12"
        assert [p.name for p in tmp_path.iterdir()] == ["instruments-2026-12-12.json"]
        master.resolve("RELIANCE")
        assert source.calls == 1  # not again before STALE_RETRY_SECONDS

        master._retry_at = 0
        source.published = date(2026, 12, 14)
        master.resolve("RELIANCE")
        assert source.calls == 2 and master.as_of == "2026-12-14"
        assert [p.name for p in tmp_path.iterdir()] == ["instruments-2026-12-14.json"]

    def test_still_stale_on_the_second_look_is_accepted_for_the_day(self, master, source):
        source.published = date(2026, 12, 12)
        master.resolve("NIFTY")
        master._retry_at = 0
        master.resolve("NIFTY")
        master._retry_at = 0
        master.resolve("NIFTY")
        assert source.calls == 2

    def test_a_publish_date_in_the_future_counts_as_today(self, master, source):
        source.published = date(2026, 12, 15)
        master.resolve("NIFTY")
        assert master.as_of == "2026-12-14"


class SpyLock:
    """A lock that reports when a second caller starts waiting for it."""

    def __init__(self):
        self._lock = threading.Lock()
        self.acquires = 0
        self.second_caller = threading.Event()

    def acquire(self, *args, **kwargs):
        self.acquires += 1
        if self.acquires == 2:
            self.second_caller.set()
        return self._lock.acquire(*args, **kwargs)

    def release(self):
        self._lock.release()


class TestConcurrency:
    @pytest.fixture
    def slow(self, source):
        """Make the download block until released."""
        source.entered, source.release = threading.Event(), threading.Event()
        real = source.__call__

        def blocking(url):
            source.entered.set()
            assert source.release.wait(5)
            return real(url)

        return blocking

    def test_lookups_do_not_wait_for_a_refresh_once_a_list_is_loaded(self, master, source, clock, slow):
        master.resolve("NIFTY")
        clock.day = date(2026, 12, 15)
        master._fetch = slow
        refresher = threading.Thread(target=master.resolve, args=("NIFTY",))
        refresher.start()
        assert source.entered.wait(5)

        answers = []
        reader = threading.Thread(target=lambda: answers.append(master.resolve("RELIANCE")))
        reader.start()
        reader.join(2)
        try:
            assert not reader.is_alive(), "lookup blocked behind the refresh"
            assert answers == [("2885", "NSE_EQ", "EQUITY")]
            assert master.as_of == "2026-12-14"  # still yesterday's list
        finally:
            source.release.set()
            refresher.join(5)
            reader.join(5)
        assert master.as_of == "2026-12-15" and source.calls == 2

    def test_cold_start_waiters_do_not_download_again(self, tmp_path, source, clock, slow):
        blocker = tmp_path / "file"
        blocker.write_text("")
        # No cache file can be written, so only the re-check under the lock prevents a second download
        master = InstrumentMaster("u", blocker / "data", fetch=slow, today=clock)
        master._lock = SpyLock()
        answers = []
        threads = [threading.Thread(target=lambda: answers.append(master.resolve("RELIANCE"))) for _ in range(2)]
        threads[0].start()
        assert source.entered.wait(5)
        threads[1].start()
        assert master._lock.second_caller.wait(5)
        source.release.set()
        for thread in threads:
            thread.join(5)
        assert answers == [("2885", "NSE_EQ", "EQUITY")] * 2
        assert source.calls == 1

    def test_cold_start_wait_is_bounded(self, master, source, slow, monkeypatch):
        monkeypatch.setattr(instruments, "COLD_START_WAIT_SECONDS", 0.05)
        master._fetch = slow
        loader = threading.Thread(target=master.resolve, args=("NIFTY",))
        loader.start()
        assert source.entered.wait(5)
        try:
            assert master.resolve("NIFTY") == ("13", "IDX_I", "INDEX")  # built-in fallback meanwhile
            assert master.resolve("RELIANCE") is None
        finally:
            source.release.set()
            loader.join(5)
        assert master.resolve("RELIANCE") == ("2885", "NSE_EQ", "EQUITY")


class FakeResponse:
    def __init__(self, chunks, headers=None, status=200, on_chunk=lambda: None):
        self.chunks, self.headers, self.status, self.on_chunk = chunks, headers or {}, status, on_chunk
        self.closed = False

    def raise_for_status(self):
        if self.status != 200:
            raise requests.HTTPError(f"{self.status}")

    def iter_content(self, chunk_size):
        for chunk in self.chunks:
            self.on_chunk()
            yield chunk

    def close(self):
        self.closed = True


class TestDownload:
    def _get(self, monkeypatch, response):
        seen = {}

        def get(url, **kwargs):
            seen.update(kwargs, url=url)
            return response

        monkeypatch.setattr(instruments.requests, "get", get)
        return seen

    def test_streams_lines_across_chunks_with_timeouts(self, monkeypatch):
        response = FakeResponse([b"A,B\r\nNSE,\xe2", b"\x82\xb9\n", b"last"],
                                {"Last-Modified": "Sat, 12 Dec 2026 02:50:07 GMT"})
        seen = self._get(monkeypatch, response)
        lines, published = instruments.download("https://example.invalid/x.csv")
        assert published == date(2026, 12, 12)
        assert [line.rstrip("\r") for line in lines] == ["A,B", "NSE,\u20b9", "last"]
        assert seen["stream"] is True and seen["timeout"] == (10, 30)
        assert response.closed

    def test_last_modified_is_read_in_the_configured_timezone(self, monkeypatch):
        # 20:00 GMT is already the next day in Asia/Kolkata
        self._get(monkeypatch, FakeResponse([], {"Last-Modified": "Sat, 12 Dec 2026 20:00:00 GMT"}))
        assert instruments.download("u")[1] == date(2026, 12, 13)

    @pytest.mark.parametrize("headers", [{}, {"Last-Modified": "not a date"}])
    def test_missing_or_bad_last_modified(self, monkeypatch, headers):
        self._get(monkeypatch, FakeResponse([], headers))
        assert instruments.download("u")[1] is None

    def test_http_error_closes_the_response(self, monkeypatch):
        response = FakeResponse([], status=503)
        self._get(monkeypatch, response)
        with pytest.raises(requests.HTTPError):
            instruments.download("u")
        assert response.closed

    def test_slow_stream_hits_the_deadline(self, monkeypatch):
        now = [1000.0]
        monkeypatch.setattr(instruments.time, "monotonic", lambda: now[0])

        def a_chunk_takes_25_seconds():
            now[0] += 25

        response = FakeResponse([b"row\n"] * 10, on_chunk=a_chunk_takes_25_seconds)
        self._get(monkeypatch, response)
        lines, _ = instruments.download("u")
        received = []
        with pytest.raises(instruments.InstrumentError, match="too long"):
            for line in lines:
                received.append(line)
        assert received == ["row", "row"]  # 25 s and 50 s pass, 75 s is over the 60 s deadline
        assert response.closed

    def test_slow_download_falls_back(self, monkeypatch, tmp_path, clock):
        now = [1000.0]
        monkeypatch.setattr(instruments.time, "monotonic", lambda: now[0])

        def a_chunk_takes_a_minute():
            now[0] += 61

        self._get(monkeypatch, FakeResponse([b"x\n"] * 3, on_chunk=a_chunk_takes_a_minute))
        master = InstrumentMaster("u", tmp_path, today=clock)
        assert master.resolve("NIFTY") == ("13", "IDX_I", "INDEX")
        assert master.source == "fallback"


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

    @pytest.mark.parametrize("path", [
        "/api/v1/option-chain/INDIA%20VIX",
        "/api/v1/option-chain/india%20vix/2026-12-29",
        "/api/v1/expiry-dates/NIFTY%20100",
        "/api/v1/underlying-price/INDIA%20VIX",
        "/api/v1/strike-by-delta/INDIA%20VIX/2026-12-29/0.3/CE",
    ])
    def test_option_routes_reject_underlyings_without_options(self, client, auth_headers, loaded, sent, path):
        resp = client.get(path, headers=auth_headers)
        assert resp.status_code == 400
        assert "has no listed options" in resp.get_json()["error"]
        assert sent == []

    def test_candles_work_for_an_index_without_options(self, client, auth_headers, loaded, sent):
        resp = client.get("/api/v1/ohlc/daily/INDIA%20VIX", headers=auth_headers)
        assert resp.status_code == 200 and resp.get_json()["data"]["symbol"] == "INDIA VIX"
        assert sent[0][1]["securityId"] == "21"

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
