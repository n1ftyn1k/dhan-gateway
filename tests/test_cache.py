"""In-process cache fallback used when REDIS_URL is not set."""
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from dhan_gateway import cache_manager as cm
from dhan_gateway.cache_manager import CacheManager, MemoryCache
from dhan_gateway.routes import _common
from dhan_gateway.routes._common import cached_fetch


def test_falls_back_to_memory_without_redis_url():
    manager = CacheManager()
    assert isinstance(manager.client, MemoryCache)
    assert manager.redis_available is False
    assert manager.health_check() == {"backend": "memory", "redis_available": False, "available": True}


def test_falls_back_to_memory_when_redis_unreachable(monkeypatch):
    monkeypatch.setattr(cm.config, "REDIS_URL", "redis://127.0.0.1:1/0")
    monkeypatch.setattr(cm.time, "sleep", lambda _: None)
    manager = CacheManager()
    assert isinstance(manager.client, MemoryCache)


def test_set_get_delete_roundtrip():
    manager = CacheManager()
    assert manager.set("option_chain", {"underlying_price": 24000.5}, symbol="nifty", expiry="2026-12-29")
    assert manager.get("option_chain", symbol="NIFTY", expiry="2026-12-29") == {"underlying_price": 24000.5}
    assert manager.delete("option_chain", symbol="NIFTY", expiry="2026-12-29")
    assert manager.get("option_chain", symbol="NIFTY", expiry="2026-12-29") is None


def test_entries_expire(monkeypatch):
    cache = MemoryCache()
    now = [1000.0]
    monkeypatch.setattr(cm.time, "monotonic", lambda: now[0])
    cache.setex("dhanhq:k", 10, "v")
    assert cache.get("dhanhq:k") == "v"
    now[0] += 10
    assert cache.get("dhanhq:k") is None
    assert cache.keys("dhanhq:*") == []


def test_clear_pattern():
    manager = CacheManager()
    manager.set("expiry_dates", {"dates": []}, symbol="NIFTY")
    manager.set("expiry_dates", {"dates": []}, symbol="SENSEX")
    assert manager.get_cache_stats()["total_dhanhq_keys"] == 2
    assert manager.clear_all_dhanhq() == 2


def test_memory_stays_bounded(monkeypatch):
    """The oldest entries make room; long backtests would otherwise fill the memory within the hour."""
    monkeypatch.setattr(cm, "MAX_MEMORY_CHARS", 100)
    cache = MemoryCache()
    for number in range(5):
        cache.setex(f"k{number}", 60, "x" * 30)
    assert cache.keys("*") == ["k2", "k3", "k4"]
    cache.setex("k2", 60, "y" * 30)  # written again, so now the newest
    cache.setex("k5", 60, "x" * 30)
    assert cache.keys("*") == ["k4", "k2", "k5"]
    cache.delete("k2")
    cache.setex("k6", 60, "x" * 30)
    assert cache.keys("*") == ["k4", "k5", "k6"]


def test_waiting_requests_take_turns_when_nothing_is_cached():
    """An empty answer is not cached: whoever waited asks Dhan again, but never at the same time as another."""
    running, most, lock = 0, 0, threading.Lock()

    def fetch():
        nonlocal running, most
        with lock:
            running += 1
            most = max(most, running)
        time.sleep(0.05)
        with lock:
            running -= 1

    def request(delay):
        time.sleep(delay)
        cached_fetch("option_chain:NIFTY:2026-12-29", lambda: None, fetch, lambda data: None)

    with ThreadPoolExecutor(4) as pool:
        list(pool.map(request, (0, 0.01, 0.07, 0.08)))
    assert most == 1


def test_locks_go_when_nobody_needs_them():
    def fail():
        raise RuntimeError("Dhan is down")

    with pytest.raises(RuntimeError):
        cached_fetch("option_chain:SENSEX:2026-12-31", lambda: None, fail, lambda data: None)
    assert "option_chain:SENSEX:2026-12-31" not in _common._flight_locks
