"""Expiry dates of index options since 2022, and the names Dhan's past option data has for them."""

from collections.abc import Iterable, Iterator
from datetime import date, timedelta
from functools import lru_cache
from itertools import pairwise, takewhile
from typing import NamedTuple

from dhan_gateway.market_calendar import OutsideCalendarError, market_day
from dhan_gateway.past_calendar import CLOSED, EXPIRIES, LISTED, SPECIAL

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
    """An expiry date; `monthly` as Dhan counts it, the last expiry in a calendar month.

    That is not always the exchange's monthly contract: a holiday on the first of a month can move a
    weekly expiry to the end of the month before.
    """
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
def _listed(symbol: str) -> tuple[date, ...]:
    """The expiries before `RULE_FROM`."""
    months = (line.split(':') for line in EXPIRIES[symbol].strip().splitlines())
    return tuple(date.fromisoformat(f'{month.strip()}-{day}') for month, days in months for day in days.split())


def _dates_from(symbol: str, first: date) -> Iterator[date]:
    yield from (day for day in _listed(symbol) if day >= first)

    contracts = CONTRACTS[symbol]
    first = max(first, RULE_FROM)
    nominal = first + timedelta(days=(contracts.weekday - first.weekday()) % 7)
    while True:
        if contracts.weekly or (nominal + WEEK).month != nominal.month:
            # An expiry on a holiday moves to the trading day before it
            day = nominal
            while not is_trading_day(day):
                day -= timedelta(days=1)
            if day >= first:
                yield day
        nominal += WEEK


def _with_months(days: Iterable[date]) -> Iterator[Expiry]:
    return (Expiry(day, monthly=day.month != following.month) for day, following in pairwise(days))


def expiries_from(symbol: str, first: date) -> Iterator[Expiry]:
    """The expiries of an index on and after a day, without end."""
    return _with_months(_dates_from(symbol, first))


def dhan_label(symbol: str, expiry: date, day: date) -> Label | None:
    """What Dhan calls an expiry on a day; None if it has expired, does not exist or is too far away."""
    listed = (other for other in _dates_from(symbol, day) if LISTED.get((symbol, other), day) <= day)
    upcoming = list(takewhile(lambda e: e.day <= expiry, _with_months(listed)))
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
