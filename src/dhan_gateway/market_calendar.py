"""NSE/BSE trading calendar for equity and equity derivatives.

Dhan has no holiday endpoint for the Indian market, so the dates are kept here,
copied from exchange circulars. To add a year: extend HOLIDAYS and
SPECIAL_SESSIONS from the exchanges' December circular, and LAST_DAY with them.
Changes announced between releases go in MARKET_EXTRA_HOLIDAYS and
MARKET_EXTRA_SESSIONS.
"""

from collections.abc import Iterator
from datetime import date, datetime, timedelta
from typing import NamedTuple
from zoneinfo import ZoneInfo

from dhan_gateway.client import MarketDay, MarketHolidays, MarketHours, MarketStatus
from dhan_gateway.config import Config

# The exchanges' own timezone, whatever TIMEZONE says
IST = ZoneInfo('Asia/Kolkata')

FIRST_DAY = date(2026, 1, 1)
LAST_DAY = date(2027, 12, 31)

# Weekday closures only.
# 2026: https://www.bseindia.com/static/markets/marketinfo/listholi
# 2027: BSE notice 20261222-8
HOLIDAYS = {
    date(2026, 1, 15): 'Municipal election in Mumbai',
    date(2026, 1, 26): 'Republic Day',
    date(2026, 3, 3): 'Holi',
    date(2026, 3, 26): 'Shri Ram Navami',
    date(2026, 3, 31): 'Shri Mahavir Jayanti',
    date(2026, 4, 3): 'Good Friday',
    date(2026, 4, 14): 'Dr. Baba Saheb Ambedkar Jayanti',
    date(2026, 5, 1): 'Maharashtra Day',
    date(2026, 5, 28): 'Bakri Id',
    date(2026, 6, 26): 'Muharram',
    date(2026, 9, 14): 'Ganesh Chaturthi',
    date(2026, 10, 2): 'Mahatma Gandhi Jayanti',
    date(2026, 10, 20): 'Dussehra',
    date(2026, 11, 10): 'Diwali Balipratipada',
    date(2026, 11, 24): 'Guru Nanak Jayanti',
    date(2026, 12, 25): 'Christmas',
    date(2027, 1, 26): 'Republic Day',
    date(2027, 3, 10): 'Id-Ul-Fitr',
    date(2027, 3, 22): 'Holi',
    date(2027, 3, 26): 'Good Friday',
    date(2027, 4, 14): 'Dr. Baba Saheb Ambedkar Jayanti',
    date(2027, 4, 15): 'Shri Ram Navami',
    date(2027, 4, 19): 'Shri Mahavir Jayanti',
    date(2027, 5, 17): 'Bakri Id',
    date(2027, 6, 16): 'Muharram',
    date(2027, 10, 29): 'Diwali Laxmi Pujan',
}


class Session(NamedTuple):
    """One day's continuous trading, as (open, close) in HH:MM IST; None where not announced yet."""
    equity: tuple[str | None, str | None]
    derivatives: tuple[str | None, str | None]


# Sessions on days that are otherwise closed
SPECIAL_SESSIONS = {
    # NSE/FAOP/72352
    date(2026, 2, 1): ('Union Budget', Session(('09:15', '15:30'), ('09:15', '15:30'))),
    # NSE/CMTR/76941, NSE/FAOP/76940
    date(2026, 11, 8): ('Diwali Muhurat trading', Session(('14:20', '15:30'), ('14:20', '15:40'))),
    # Hours to be notified (BSE notice 20261222-8)
    date(2027, 10, 29): ('Diwali Muhurat trading', Session((None, None), (None, None))),
}

# Regular hours from each date on, newest first. Derivatives trade past the closing auction in the cash
# market: NSE/FAOP/75472 (August 2026) and SEBI's circular of 15 October 2026 (December 2026)
REGULAR_SESSIONS = (
    (date(2026, 12, 7), Session(('09:15', '15:30'), ('09:15', '15:45'))),
    (date(2026, 8, 3), Session(('09:15', '15:30'), ('09:15', '15:40'))),
    (FIRST_DAY, Session(('09:15', '15:30'), ('09:15', '15:30'))),
)


class OutsideCalendarError(LookupError):
    """The calendar has no data for the requested date or year."""

    def __init__(self) -> None:
        super().__init__(f"The market calendar covers {FIRST_DAY.year} to {LAST_DAY.year}. "
                         "Upgrade dhan-gateway for later years.")


def ignored_settings() -> list[str]:
    """MARKET_EXTRA_* dates the calendar never reaches; most likely typos."""
    days = Config.MARKET_EXTRA_HOLIDAYS | Config.MARKET_EXTRA_SESSIONS.keys()
    return [day.isoformat() for day in sorted(days) if not FIRST_DAY <= day <= LAST_DAY]


def _lookup(day: date) -> tuple[Session | None, str | None]:
    """(session, description) of a day inside the calendar; the session is None when the market is closed."""
    name, special = SPECIAL_SESSIONS.get(day, (None, None))
    if day in Config.MARKET_EXTRA_SESSIONS:
        start, equity_close, derivatives_close = Config.MARKET_EXTRA_SESSIONS[day]
        session = Session((start, equity_close), (start, derivatives_close))
        return session, name or 'Special session (MARKET_EXTRA_SESSIONS)'
    if day in Config.MARKET_EXTRA_HOLIDAYS:
        return None, HOLIDAYS.get(day, 'Holiday (MARKET_EXTRA_HOLIDAYS)')
    if special:
        return special, name
    if day in HOLIDAYS:
        return None, HOLIDAYS[day]
    if day.weekday() >= 5:
        return None, 'Weekend'
    return next(session for start, session in REGULAR_SESSIONS if day >= start), None


def _hours(hours: tuple[str | None, str | None]) -> MarketHours:
    return {'open': hours[0], 'close': hours[1]}


def _days_from(day: date, step: int) -> Iterator[date]:
    """The days after (step 1) or before (step -1) a day, to the end of the calendar."""
    day += timedelta(step)
    while FIRST_DAY <= day <= LAST_DAY:
        yield day
        day += timedelta(step)


def _nearest_trading_day(day: date, step: int) -> str | None:
    return next((other.isoformat() for other in _days_from(day, step) if _lookup(other)[0]), None)


def market_day(day: date) -> MarketDay:
    """Whether the market trades on a day, its hours, and the trading days around it.

    Raises:
        OutsideCalendarError: there is no data for that year.
    """
    if not FIRST_DAY <= day <= LAST_DAY:
        raise OutsideCalendarError
    session, description = _lookup(day)
    equity, derivatives = session or Session((None, None), (None, None))
    return {
        'date': day.isoformat(),
        'is_trading_day': session is not None,
        'description': description,
        'equity': _hours(equity),
        'derivatives': _hours(derivatives),
        'previous_trading_day': _nearest_trading_day(day, -1),
        'next_trading_day': _nearest_trading_day(day, 1),
    }


def market_status(now: datetime) -> MarketStatus:
    """`market_day` for today, plus whether each segment is open at `now` (in IST)."""
    day = market_day(now.date())

    def is_open(hours: MarketHours) -> bool | None:
        if not day['is_trading_day']:
            return False
        if hours['open'] is None or hours['close'] is None:
            return None
        return hours['open'] <= now.strftime('%H:%M') < hours['close']

    return {
        **day,
        'as_of': now.isoformat(timespec='seconds'),
        'equity_open': is_open(day['equity']),
        'derivatives_open': is_open(day['derivatives']),
    }


def market_holidays(year: int) -> MarketHolidays:
    """Weekday closures and special sessions of a year.

    Raises:
        OutsideCalendarError: there is no data for that year.
    """
    if not FIRST_DAY.year <= year <= LAST_DAY.year:
        raise OutsideCalendarError
    holidays = HOLIDAYS.keys() | Config.MARKET_EXTRA_HOLIDAYS
    sessions = SPECIAL_SESSIONS.keys() | Config.MARKET_EXTRA_SESSIONS.keys()
    result: MarketHolidays = {'year': year, 'holidays': [], 'special_sessions': []}
    for day in sorted(day for day in holidays | sessions if day.year == year):
        session, description = _lookup(day)
        # A Muhurat session is held on a holiday; any other session means the holiday was moved or dropped
        if day in holidays and day.weekday() < 5 and (session is None or day in SPECIAL_SESSIONS):
            result['holidays'].append({
                'date': day.isoformat(), 'description': HOLIDAYS.get(day) or description or ''})
        if day in sessions and session:
            result['special_sessions'].append({
                'date': day.isoformat(), 'description': description or '',
                'equity': _hours(session.equity), 'derivatives': _hours(session.derivatives)})
    return result
