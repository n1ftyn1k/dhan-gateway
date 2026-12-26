"""Expiry dates of index options since 2022, and the names Dhan's past option data has for them."""

from collections.abc import Iterator
from datetime import date, timedelta
from functools import lru_cache
from itertools import takewhile
from typing import NamedTuple

from dhan_gateway.market_calendar import OutsideCalendarError, market_day
from dhan_gateway.past_calendar import CLOSED, EXPIRIES, SPECIAL

TUESDAY, THURSDAY = 1, 3
# Dhan's past option data starts here
FIRST_DAY = date(2022, 1, 1)
# From here on the dates follow from the weekday and the market calendar
RULE_FROM = date(2026, 1, 1)
WEEK = timedelta(days=7)


class Contracts(NamedTuple):
    """How an index's options are listed today."""
    strike_step: int
    weekday: int
    weekly: bool


CONTRACTS = {
    'NIFTY': Contracts(50, TUESDAY, weekly=True),
    'BANKNIFTY': Contracts(100, TUESDAY, weekly=False),
    'FINNIFTY': Contracts(50, TUESDAY, weekly=False),
    'SENSEX': Contracts(100, THURSDAY, weekly=True),
}


class Expiry(NamedTuple):
    day: date
    monthly: bool


class Label(NamedTuple):
    """Dhan's name for an expiry on one day, such as the second-nearest week."""
    flag: str  # WEEK or MONTH
    code: int  # 1 is the nearest

    @property
    def reach(self) -> int:
        """How many strikes from the money Dhan has data for, on each side."""
        return 10 if self.code == 1 else 3


def is_trading_day(day: date) -> bool:
    """Whether the market trades on a day; every weekday does in years without a calendar."""
    if day in SPECIAL:
        return True
    try:
        return market_day(day)['is_trading_day']
    except OutsideCalendarError:
        return day.weekday() < 5 and day not in CLOSED


@lru_cache
def _listed(symbol: str) -> tuple[Expiry, ...]:
    """The expiries before `RULE_FROM`."""
    found = []
    for line in EXPIRIES[symbol].strip().splitlines():
        month, days = line.split(':')
        found += [Expiry(date.fromisoformat(f"{month.strip()}-{day.rstrip('*')}"), day.endswith('*'))
                  for day in days.split()]
    return tuple(found)


def expiries_from(symbol: str, first: date) -> Iterator[Expiry]:
    """The expiries of an index on and after a day, without end."""
    yield from (expiry for expiry in _listed(symbol) if expiry.day >= first)

    contracts = CONTRACTS[symbol]
    first = max(first, RULE_FROM)
    nominal = first + timedelta(days=(contracts.weekday - first.weekday()) % 7)
    while True:
        monthly = (nominal + WEEK).month != nominal.month
        if monthly or contracts.weekly:
            # An expiry on a holiday moves to the trading day before it
            day = nominal
            while not is_trading_day(day):
                day -= timedelta(days=1)
            if day >= first:
                yield Expiry(day, monthly)
        nominal += WEEK


def dhan_label(symbol: str, expiry: date, day: date) -> Label | None:
    """What Dhan calls an expiry on a day; None if it has expired, does not exist or is too far away."""
    upcoming = list(takewhile(lambda e: e.day <= expiry, expiries_from(symbol, day)))
    if not upcoming or upcoming[-1].day != expiry:
        return None
    if upcoming[-1].monthly:
        label = Label('MONTH', sum(e.monthly for e in upcoming))
    else:
        label = Label('WEEK', len(upcoming))
    return label if label.code <= 3 else None


def nearest_expiries(symbol: str, day: date) -> list[date]:
    """The last expiry before a day and the first one on or after it."""
    before = [e.day for e in takewhile(lambda e: e.day < day, expiries_from(symbol, max(day - 9 * WEEK, FIRST_DAY)))]
    return [*before[-1:], next(expiries_from(symbol, day)).day]
