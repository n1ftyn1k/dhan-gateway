"""
Cache Manager module for dhan-gateway.

Caches DhanHQ responses in Redis when REDIS_URL is set, otherwise in an
in-process TTL cache exposing the same (small) client interface.
"""

import fnmatch
import json
import logging
import threading
import time
from datetime import datetime
from typing import Any, Dict, List, Optional

from dhan_gateway.config import get_config

# Setup logging
logger = logging.getLogger(__name__)

# Configuration
config = get_config()


# Of cached JSON, which is ASCII: some 64 MB
MAX_MEMORY_CHARS = 64_000_000


class MemoryCache:
    """In-process TTL cache implementing the subset of the Redis client API used here.

    Beyond `MAX_MEMORY_CHARS` the entries written longest ago make room for new ones.
    """

    def __init__(self):
        self._data = {}
        self._chars = 0
        self._lock = threading.Lock()

    def ping(self) -> bool:
        return True

    def setex(self, key: str, ttl_seconds: int, value: str) -> bool:
        with self._lock:
            self._drop(key)
            self._data[key] = (time.monotonic() + ttl_seconds, value)
            self._chars += len(value)
            while self._chars > MAX_MEMORY_CHARS:
                self._drop(next(iter(self._data)))
        return True

    def _drop(self, key: str) -> bool:
        entry = self._data.pop(key, None)
        if entry is not None:
            self._chars -= len(entry[1])
        return entry is not None

    def get(self, key: str) -> Optional[str]:
        with self._lock:
            entry = self._data.get(key)
            if entry is None:
                return None
            if entry[0] <= time.monotonic():
                self._drop(key)
                return None
            return entry[1]

    def delete(self, *keys: str) -> int:
        with self._lock:
            return sum(self._drop(key) for key in keys)

    def keys(self, pattern: str = "*") -> List[str]:
        now = time.monotonic()
        with self._lock:
            return [k for k, (expires, _) in self._data.items() if expires > now and fnmatch.fnmatchcase(k, pattern)]


class CacheManager:
    """Cache manager backed by Redis, or by MemoryCache when Redis is not configured/reachable."""

    def __init__(self):
        self.client = None
        self.redis_available = False
        self._init_client()

    def _init_client(self):
        """Connect to Redis if REDIS_URL is set; otherwise use the in-process cache."""
        if config.REDIS_URL:
            max_retries = 3
            retry_delay = 2
            for attempt in range(max_retries):
                try:
                    import redis

                    client = redis.from_url(
                        config.REDIS_URL,
                        decode_responses=True,
                        socket_connect_timeout=5,
                        socket_timeout=5,
                        retry_on_timeout=True,
                        health_check_interval=30
                    )
                    client.ping()
                    self.client = client
                    self.redis_available = True
                    logger.info("Redis connected successfully")
                    return
                except Exception as e:
                    logger.warning(f"Redis connection attempt {attempt + 1} failed ({type(e).__name__})")
                    if attempt < max_retries - 1:
                        time.sleep(retry_delay)
            logger.warning("Redis unreachable, falling back to in-process cache")

        self.client = MemoryCache()

    def _get_cache_key(self, key_type: str, **kwargs) -> str:
        """
        Generate standardized cache key.

        Args:
            key_type: Type of cache (option_chain, ohlc, etc.)
            **kwargs: Key parameters

        Returns:
            str: Formatted cache key
        """
        if key_type == "option_chain":
            symbol = kwargs.get('symbol', '').upper()
            expiry = kwargs.get('expiry', '')
            return f"dhanhq:option_chain:{symbol}:{expiry}"

        elif key_type == "ohlc":
            symbol = kwargs.get('symbol', '').upper()
            interval = kwargs.get('interval', 'daily')
            from_date = kwargs.get('from_date', '')
            to_date = kwargs.get('to_date', '')
            return f"dhanhq:ohlc:{symbol}:{interval}:{from_date}:{to_date}"

        elif key_type == "expiry_dates":
            symbol = kwargs.get('symbol', '').upper()
            return f"dhanhq:expiry_dates:{symbol}"

        elif key_type == "underlying_price":
            symbol = kwargs.get('symbol', '').upper()
            return f"dhanhq:underlying_price:{symbol}"

        elif key_type == "strike_by_delta":
            symbol = kwargs.get('symbol', '').upper()
            expiry = kwargs.get('expiry', '')
            delta = kwargs.get('delta', '')
            option_type = kwargs.get('option_type', '').upper()
            return f"dhanhq:strike_delta:{symbol}:{expiry}:{delta}:{option_type}"

        else:
            return f"dhanhq:{key_type}:{':'.join(str(v) for v in kwargs.values())}"

    def _get_ttl_for_type(self, data_type: str) -> int:
        """
        Get TTL (time to live) in seconds for different data types.

        Args:
            data_type: Type of data being cached

        Returns:
            int: TTL in seconds
        """
        ttl_mapping = {
            "option_chain": config.CACHE_OPTION_CHAIN_TTL,
            "ohlc": config.CACHE_OHLC_TTL,
            "past_option": config.CACHE_OHLC_TTL,
            "expiry_dates": config.CACHE_EXPIRY_TTL,
            "underlying_price": config.CACHE_UNDERLYING_PRICE_TTL,
            "strike_by_delta": config.CACHE_OPTION_CHAIN_TTL  # Same as option chain
        }
        return ttl_mapping.get(data_type, 300)  # Default 5 minutes

    def set(self, key_type: str, data: Dict[str, Any], ttl_seconds: int = None, **kwargs) -> bool:
        """
        Set cache value with TTL.

        Args:
            key_type: Type of cache
            data: Data to cache
            ttl_seconds: Time to live (optional, uses default for type)
            **kwargs: Key parameters

        Returns:
            bool: Success status
        """
        cache_key = self._get_cache_key(key_type, **kwargs)

        if ttl_seconds is None:
            ttl_seconds = self._get_ttl_for_type(key_type)

        try:
            self.client.setex(cache_key, ttl_seconds, json.dumps(data, default=str))
            logger.debug(f"Cache set: {cache_key} (TTL: {ttl_seconds}s)")
            return True
        except Exception as e:
            logger.error(f"Cache set failed for {cache_key} ({type(e).__name__})")
            return False

    def get(self, key_type: str, **kwargs) -> Optional[Dict[str, Any]]:
        """
        Get cache value.

        Args:
            key_type: Type of cache
            **kwargs: Key parameters

        Returns:
            Dict or None: Cached data if available and valid
        """
        cache_key = self._get_cache_key(key_type, **kwargs)

        try:
            cached_data = self.client.get(cache_key)
            if cached_data:
                logger.debug(f"Cache hit: {cache_key}")
                return json.loads(cached_data)
            logger.debug(f"Cache miss: {cache_key}")
            return None
        except Exception as e:
            logger.error(f"Cache get failed for {cache_key} ({type(e).__name__})")
            return None

    def delete(self, key_type: str, **kwargs) -> bool:
        """
        Delete cache entry.

        Args:
            key_type: Type of cache
            **kwargs: Key parameters

        Returns:
            bool: Success status
        """
        cache_key = self._get_cache_key(key_type, **kwargs)

        try:
            return bool(self.client.delete(cache_key))
        except Exception as e:
            logger.error(f"Cache delete failed for {cache_key} ({type(e).__name__})")
            return False

    def exists(self, key_type: str, **kwargs) -> bool:
        """Check if cache key exists and is valid."""
        return self.get(key_type, **kwargs) is not None

    def clear_pattern(self, pattern: str) -> int:
        """
        Clear all keys matching a glob pattern (e.g., "dhanhq:option_chain:*").

        Returns:
            int: Number of keys deleted
        """
        try:
            keys = self.client.keys(pattern)
            if keys:
                deleted = self.client.delete(*keys)
                logger.info(f"Cleared {deleted} cache entries matching pattern: {pattern}")
                return deleted
            return 0
        except Exception as e:
            logger.error(f"Failed to clear pattern {pattern} ({type(e).__name__})")
            return 0

    def clear_all_dhanhq(self) -> int:
        """Clear all DhanHQ cache entries."""
        return self.clear_pattern("dhanhq:*")

    def get_cache_stats(self) -> Dict[str, Any]:
        """Get cache statistics."""
        stats = {
            "backend": "redis" if self.redis_available else "memory",
            "redis_available": self.redis_available,
        }
        try:
            stats["total_dhanhq_keys"] = len(self.client.keys("dhanhq:*"))
        except Exception as e:
            logger.error(f"Failed to get cache stats ({type(e).__name__})")
        return stats

    def health_check(self) -> Dict[str, Any]:
        """Round-trip a test key through the active backend."""
        health = {
            "backend": "redis" if self.redis_available else "memory",
            "redis_available": self.redis_available,
            "available": False,
        }
        try:
            test_key = "dhanhq:health_check:test"
            self.client.setex(test_key, 10, "ok")
            health["available"] = self.client.get(test_key) == "ok"
            self.client.delete(test_key)
        except Exception as e:
            logger.error(f"Cache health check failed ({type(e).__name__})")
        return health


# Convenience functions for specific cache types
def cache_option_chain(symbol: str, expiry: str, data: Dict[str, Any]) -> bool:
    """Cache option chain data."""
    return cache_manager.set("option_chain", data, symbol=symbol, expiry=expiry)


def get_cached_option_chain(symbol: str, expiry: str) -> Optional[Dict[str, Any]]:
    """Get cached option chain data."""
    return cache_manager.get("option_chain", symbol=symbol, expiry=expiry)


def cache_ohlc_data(symbol: str, interval: str, from_date: str, to_date: str,
                   data: List[Dict[str, Any]], ttl_seconds: int = None) -> bool:
    """Cache OHLC data (ttl_seconds overrides CACHE_OHLC_TTL, e.g. for ranges still in progress)."""
    cache_data = {"data": data, "cached_at": datetime.now().isoformat()}
    return cache_manager.set("ohlc", cache_data, ttl_seconds, symbol=symbol, interval=interval,
                           from_date=from_date, to_date=to_date)


def get_cached_ohlc_data(symbol: str, interval: str, from_date: str, to_date: str) -> Optional[List[Dict[str, Any]]]:
    """Get cached OHLC data."""
    cached = cache_manager.get("ohlc", symbol=symbol, interval=interval,
                              from_date=from_date, to_date=to_date)
    return cached.get("data") if cached else None


def cache_expiry_dates(symbol: str, dates: List[str]) -> bool:
    """Cache expiry dates."""
    cache_data = {"dates": dates, "cached_at": datetime.now().isoformat()}
    return cache_manager.set("expiry_dates", cache_data, symbol=symbol)


def get_cached_expiry_dates(symbol: str) -> Optional[List[str]]:
    """Get cached expiry dates."""
    cached = cache_manager.get("expiry_dates", symbol=symbol)
    return cached.get("dates") if cached else None


def cache_underlying_price(symbol: str, price: float) -> bool:
    """Cache underlying price."""
    cache_data = {"price": price, "cached_at": datetime.now().isoformat()}
    return cache_manager.set("underlying_price", cache_data, symbol=symbol)


def get_cached_underlying_price(symbol: str) -> Optional[float]:
    """Get cached underlying price."""
    cached = cache_manager.get("underlying_price", symbol=symbol)
    return cached.get("price") if cached else None


# Global cache manager instance
cache_manager = CacheManager()
