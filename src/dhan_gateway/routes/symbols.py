"""Symbol search over the instrument master."""

from typing import Any, Dict

from flask import Blueprint, request

from dhan_gateway.instruments import INDEX, STOCK, instrument_master
from dhan_gateway.routes._common import ApiError, api_endpoint

symbols_bp = Blueprint('symbols', __name__, url_prefix='/api/v1')

MAX_RESULTS = 50


@symbols_bp.route('/symbols', methods=['GET'])
@api_endpoint
def search_symbols() -> Dict[str, Any]:
    """Indices and F&O stocks the other routes accept, option-able ones first.

    Query: q (prefix of the symbol or name), type (index|stock), limit (1-50).
    """
    kind = request.args.get('type')
    if kind is not None and kind not in (INDEX, STOCK):
        raise ApiError("type must be 'index' or 'stock'")
    try:
        limit = int(request.args.get('limit', MAX_RESULTS))
    except ValueError:
        raise ApiError("limit must be a number") from None
    if not 1 <= limit <= MAX_RESULTS:
        raise ApiError(f"limit must be between 1 and {MAX_RESULTS}")

    found = instrument_master.search(request.args.get('q', ''), kind, limit)
    return {
        'symbols': [instrument.to_dict() for instrument in found],
        'count': len(found),
        'source': instrument_master.source,
        'as_of': instrument_master.as_of,
    }
