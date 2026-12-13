"""In-process cache fallback used when REDIS_URL is not set."""
from dhan_gateway import cache_manager as cm
from dhan_gateway.cache_manager import CacheManager, MemoryCache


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
