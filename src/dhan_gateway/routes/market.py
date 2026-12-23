"""Market calendar: trading days, holidays and session hours. Never calls Dhan."""

from datetime import datetime

from flask import Blueprint, request

from dhan_gateway import market_calendar
from dhan_gateway.client import MarketDay, MarketHolidays, MarketStatus
from dhan_gateway.market_calendar import IST, OutsideCalendarError
from dhan_gateway.routes._common import ApiError, api_endpoint, parse_date

market_bp = Blueprint('market', __name__, url_prefix='/api/v1/market')


def _now() -> datetime:
    return datetime.now(IST)


@market_bp.route('/status', methods=['GET'])
@api_endpoint
def get_market_status() -> MarketStatus:
    """Whether the market is open now."""
    try:
        return market_calendar.market_status(_now())
    except OutsideCalendarError as e:
        raise ApiError(str(e), 404) from None


@market_bp.route('/day/<day>', methods=['GET'])
@api_endpoint
def get_market_day(day: str) -> MarketDay:
    """Whether the market trades on a date."""
    try:
        return market_calendar.market_day(parse_date(day, 'day'))
    except OutsideCalendarError as e:
        raise ApiError(str(e), 404) from None


@market_bp.route('/holidays', methods=['GET'])
@api_endpoint
def get_market_holidays() -> MarketHolidays:
    """Holidays and special sessions. Query: year (default: the current one)."""
    try:
        year = int(request.args.get('year', _now().year))
    except ValueError:
        raise ApiError("year must be a number") from None
    try:
        return market_calendar.market_holidays(year)
    except OutsideCalendarError as e:
        raise ApiError(str(e), 404) from None
