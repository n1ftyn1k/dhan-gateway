"""
Per-endpoint rate limits for upstream DhanHQ calls.

Dhan limits each API category separately (https://docs.dhanhq.co/api/v2/, "Rate Limits"):

    Option Chain      1 request / 3 s, and 10 unique scrips / 8 s
    Data APIs         5 requests / s, 100,000 / day
    Market Quote      1 request / s
    Non Trading APIs  20 requests / s

Every upstream call waits on the limiter of its bucket, so a burst of OHLC
calls is not held back by the option-chain interval. Limits are per process
and in memory: the daily count starts from zero after a restart.
"""

import threading
import time
from collections import deque
from datetime import date, datetime, timedelta
from datetime import time as dt_time
from typing import Any, Callable, Deque, Dict, Optional
from zoneinfo import ZoneInfo

from dhan_gateway.config import get_config

OPTION_CHAIN = 'option_chain'
DATA = 'data'
QUOTE = 'quote'
OTHER = 'other'


class DailyLimitExceeded(Exception):
    """The bucket's daily request cap is used up; waiting would not help."""

    def __init__(self, message: str, retry_after: int) -> None:
        super().__init__(message)
        # Seconds until the daily count resets
        self.retry_after = retry_after


def bucket_for(endpoint: str) -> str:
    """Map a DhanHQ endpoint path to its rate-limit bucket.

    The expiry list is documented under the Option Chain API, so it shares that
    bucket. Anything unlisted (e.g. /profile) is a Non Trading API.
    """
    if endpoint.startswith('/optionchain'):
        return OPTION_CHAIN
    if endpoint.startswith('/charts'):
        return DATA
    if endpoint.startswith('/marketfeed'):
        return QUOTE
    return OTHER


class RateLimiter:
    """One bucket: a sliding request window, a unique-key window and a daily cap.

    Each limit is off when its size is 0. Callers are serialised: a caller that
    has to wait sleeps while holding the bucket lock, so the bucket can never be
    over-granted and waiters queue up behind it. Counters sit behind a separate
    lock so stats() never waits for a sleeping caller.

    Args:
        name: Bucket name, used in error messages.
        max_calls: At most this many requests in any `period` seconds.
        period: Length of the sliding request window, in seconds.
        unique_keys: At most this many distinct keys in any `unique_window` seconds.
        unique_window: Length of the unique-key window, in seconds.
        daily_limit: Requests allowed per calendar day in `tz_name`.
        tz_name: IANA timezone whose midnight resets the daily count.
        clock: Monotonic clock, in seconds.
        sleep: Blocks for the given number of seconds.
        now: Returns the current wall-clock time in `tz_name`, for the daily count.
    """

    def __init__(self, name: str, max_calls: int = 0, period: float = 0, *, unique_keys: int = 0,
                 unique_window: float = 0, daily_limit: int = 0, tz_name: str = 'Asia/Kolkata',
                 clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep,
                 now: Optional[Callable[[], datetime]] = None) -> None:
        self.name = name
        self.period = period
        self.unique_keys = unique_keys
        self.unique_window = unique_window
        self.daily_limit = daily_limit
        self.tz_name = tz_name
        self._clock = clock
        self._sleep = sleep
        self._now = now or (lambda: datetime.now(ZoneInfo(tz_name)))
        self._lock = threading.Lock()
        self._stats_lock = threading.Lock()
        self._grants: Optional[Deque[float]] = deque(maxlen=max_calls) if max_calls > 0 and period > 0 else None
        self._key_seen: Dict[str, float] = {}
        self._day: Optional[date] = None
        self._day_count = 0
        self._requests = 0
        self._waits = 0
        self._wait_seconds = 0.0
        self._rejections = 0

    def acquire(self, key: Optional[str] = None) -> float:
        """Block until a request is allowed, then count it.

        Args:
            key: Identity for the unique-key window (the option chain's underlying scrip).

        Returns:
            Seconds spent waiting, including time queued behind other callers.

        Raises:
            DailyLimitExceeded: The daily cap is used up.
        """
        started = self._clock()
        with self._lock:
            if self.daily_limit > 0:
                self._check_daily_limit()

            while True:
                now = self._clock()
                delay = self._delay(now, key)
                if delay <= 0:
                    break
                self._sleep(delay)

            if self._grants is not None:
                self._grants.append(now)
            if key is not None and self.unique_keys > 0:
                self._key_seen[key] = now
            waited = now - started
            with self._stats_lock:
                self._day_count += 1
                self._requests += 1
                # Below a millisecond it is lock overhead, not a rate-limit wait
                if waited >= 0.001:
                    self._waits += 1
                    self._wait_seconds += waited
            return waited

    def _check_daily_limit(self) -> None:
        """Roll the daily count over at local midnight; raise if today's is used up."""
        wall = self._now()
        with self._stats_lock:
            if wall.date() != self._day:
                self._day, self._day_count = wall.date(), 0
            if self._day_count < self.daily_limit:
                return
            self._rejections += 1
        midnight = datetime.combine(wall.date() + timedelta(days=1), dt_time.min, tzinfo=wall.tzinfo)
        raise DailyLimitExceeded(
            f"DhanHQ {self.name} API daily limit reached ({self.daily_limit} requests per day). "
            f"It resets at 00:00 {self.tz_name}.",
            retry_after=max(1, int((midnight - wall).total_seconds())),
        )

    def _delay(self, now: float, key: Optional[str]) -> float:
        """Seconds until a request for `key` is allowed; <= 0 means now."""
        delay = 0.0
        if self._grants is not None and len(self._grants) == self._grants.maxlen:
            delay = self._grants[0] + self.period - now
        if key is not None and self.unique_keys > 0:
            horizon = now - self.unique_window
            self._key_seen = {k: seen for k, seen in self._key_seen.items() if seen > horizon}
            if key not in self._key_seen and len(self._key_seen) >= self.unique_keys:
                delay = max(delay, min(self._key_seen.values()) + self.unique_window - now)
        return delay

    def stats(self) -> Dict[str, Any]:
        """Counters since process start, for /metrics."""
        with self._stats_lock:
            stats: Dict[str, Any] = {
                'requests': self._requests,
                'waits': self._waits,
                'wait_seconds_total': round(self._wait_seconds, 3),
                'rejections': self._rejections,
            }
            if self.daily_limit > 0:
                stats['daily_limit'] = self.daily_limit
                stats['daily_count'] = self._day_count if self._day == self._now().date() else 0
            return stats


def build_limiters(config: Any, **clock: Any) -> Dict[str, RateLimiter]:
    """Create one limiter per bucket from the RATE_LIMIT_* settings.

    Args:
        config: The Config class (or anything with the same attributes).
        **clock: `clock`, `sleep` and `now` overrides, for tests.
    """
    return {
        OPTION_CHAIN: RateLimiter(
            OPTION_CHAIN, 1, config.RATE_LIMIT_OPTION_CHAIN_SECONDS,
            unique_keys=config.RATE_LIMIT_OPTION_CHAIN_SCRIPS,
            unique_window=config.RATE_LIMIT_OPTION_CHAIN_SCRIPS_WINDOW, **clock,
        ),
        DATA: RateLimiter(
            DATA, config.RATE_LIMIT_DATA_PER_SECOND, 1,
            daily_limit=config.RATE_LIMIT_DATA_PER_DAY, tz_name=config.TIMEZONE, **clock,
        ),
        QUOTE: RateLimiter(QUOTE, config.RATE_LIMIT_QUOTE_PER_SECOND, 1, **clock),
        OTHER: RateLimiter(OTHER, config.RATE_LIMIT_OTHER_PER_SECOND, 1, **clock),
    }


# Shared by everything in this process that calls DhanHQ
limiters = build_limiters(get_config())
