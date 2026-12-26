"""Builds the OpenAPI 3.1 document served at /openapi.json.

Paths and methods come from the Flask URL map, response shapes from TypedDicts:
the ones `dhan_gateway.client` already publishes, plus the server-only ones
below. `OPERATIONS` adds what neither can say (summaries, query parameters,
error statuses). A JSON route missing from it raises KeyError at startup, and
the test suite checks requests and responses against the document.
"""

import re
from dataclasses import dataclass
from types import NoneType, UnionType
from typing import Any, Literal, NotRequired, TypedDict, Union, get_args, get_origin, get_type_hints, is_typeddict

from dhan_gateway import __version__
from dhan_gateway.client import (
    ExpiryDates,
    MarketDay,
    MarketHolidays,
    MarketStatus,
    Ohlc,
    OptionChain,
    PastOption,
    StrikeByDelta,
    SymbolSearch,
    TokenStatus,
    UnderlyingPrice,
)
from dhan_gateway.demo import is_marked
from dhan_gateway.expiries import CONTRACTS
from dhan_gateway.expiries import FIRST_DAY as FIRST_OPTION_DAY
from dhan_gateway.instruments import INDEX, STOCK
from dhan_gateway.market_calendar import FIRST_DAY, LAST_DAY
from dhan_gateway.routes.ohlc import DAILY, INTRADAY_INTERVALS, MAX_INTRADAY_DAYS
from dhan_gateway.routes.past_option import DEFAULT_INTERVAL, INTERVALS, MAX_DAYS
from dhan_gateway.routes.symbols import MAX_RESULTS
from dhan_gateway.security import OPEN_PATHS

# Served to browsers, not part of the API
UNDOCUMENTED = frozenset({'static', 'manual_auth', 'docs'})

TAGS = {
    'option_chain': 'Option chains with greeks, expiries, strike by delta and symbol search.',
    'ohlc_data': 'Daily and intraday candles. Both ends of a date range are inclusive.',
    'market_calendar': 'NSE/BSE trading days, holidays and session hours, for equity and equity derivatives.',
    'authentication': "State and renewal of the gateway's Dhan access token. The token itself is never returned.",
    'monitoring': 'Container probes (no API key) and service metrics.',
}

ERRORS = {
    400: 'A parameter or the request body is invalid, or Dhan rejected the request.',
    401: 'The gateway API key is missing or wrong.',
    403: 'Token actions are not available in demo mode.',
    404: 'Unknown symbol, or nothing matches the request.',
    429: "Dhan's daily data-API cap is used up, or too many past option requests are running.",
    500: 'The upstream call or the gateway itself failed.',
    503: 'The gateway has no valid Dhan access token.',
}


class Error(TypedDict):
    success: NotRequired[bool]
    error: str
    message: NotRequired[str]
    demo: NotRequired[bool]
    timestamp: float


class ManualTokenRequest(TypedDict):
    access_token: str
    client_name: NotRequired[str | None]
    expires_hours: NotRequired[float]


class ValidateTokenRequest(TypedDict):
    access_token: str


class CompleteOauthRequest(TypedDict):
    token_id: str


class SavedToken(TypedDict):
    message: str
    client_name: str | None
    expires_hours: float
    validation_result: dict[str, Any]


class TokenValidation(TypedDict):
    is_valid: bool
    validation_result: dict[str, Any]


class RenewedToken(TypedDict):
    success: bool
    access_token: Literal['***saved***']
    expires_at: str


class ConsentStarted(TypedDict):
    success: bool
    consent_id: str
    flow_type: Literal['individual', 'partner']
    auth_url: str
    instructions: list[str]


class ConsentCompleted(TypedDict):
    success: bool
    access_token: Literal['***saved***']
    client_id: str
    client_name: str | None
    expires_at: str | None


class RefreshStarted(TypedDict):
    success: bool
    method: str
    message: str
    auth_url: str


class Message(TypedDict):
    message: str


class TokenSummary(TypedDict):
    has_token: bool | None
    is_valid: bool | None
    expires_at: str | None
    requires_refresh: bool | None


class ReminderSent(TypedDict):
    message: str
    token_status: TokenSummary


class ServiceInfo(TypedDict):
    service: str
    version: str
    status: str
    endpoints: dict[str, dict[str, str]]
    authentication_status: dict[str, bool]
    supported_symbols: list[str]
    rate_limit: str
    documentation: str
    api_docs: str
    demo: NotRequired[bool]


class DatabaseHealth(TypedDict):
    status: Literal['healthy', 'unhealthy']
    available: bool


class CacheHealth(TypedDict):
    status: Literal['healthy', 'unhealthy']
    backend: str | None


class HealthComponents(TypedDict):
    database: DatabaseHealth
    cache: CacheHealth


class Health(TypedDict):
    status: Literal['healthy', 'unhealthy']
    service: str
    timestamp: float
    version: NotRequired[str]
    components: NotRequired[HealthComponents]
    error: NotRequired[str]
    demo: NotRequired[bool]


class Readiness(TypedDict):
    ready: bool
    service: str
    timestamp: float
    checks: NotRequired[dict[str, bool]]
    error: NotRequired[str]


class Liveness(TypedDict):
    alive: bool
    service: str
    timestamp: float


class ServiceMetrics(TypedDict):
    service_name: str
    rate_limit_seconds: float
    cache_ttl_config: dict[str, int]


class CacheMetrics(TypedDict):
    backend: str
    redis_available: bool
    total_dhanhq_keys: NotRequired[int]


class LimiterMetrics(TypedDict):
    requests: int
    waits: int
    wait_seconds_total: float
    rejections: int
    daily_limit: NotRequired[int]
    daily_count: NotRequired[int]


class TokenMetrics(TypedDict):
    has_valid_token: bool
    token_expires_at: str | None
    minutes_until_expiry: int | None
    requires_refresh: bool
    auth_method: str
    oauth_configured: bool


class Metrics(TypedDict):
    service: ServiceMetrics
    database: dict[str, dict[str, int]]
    cache: CacheMetrics
    rate_limits: dict[str, LimiterMetrics]
    authentication: TokenMetrics
    timestamp: float


DATE = {'type': 'string', 'format': 'date'}

_CALENDAR_YEARS = f'The calendar covers {FIRST_DAY.year} to {LAST_DAY.year}.'

PATH_PARAMETERS = {
    'symbol': ({'type': 'string', 'examples': ['NIFTY']},
               "An index or F&O stock in Dhan's instrument master. Case, spaces, hyphens and underscores are ignored."),
    'expiry': (DATE, 'Expiry date; `/api/v1/expiry-dates/{symbol}` lists the coming ones.'),
    'strike': ({'type': 'integer', 'minimum': 1, 'examples': [25000]}, 'Strike price.'),
    'target_delta': ({'type': 'number', 'examples': [0.3]},
                     'A decimal, 0 < |delta| <= 1: 0.3 means "30 delta". The sign is ignored.'),
    'option_type': ({'type': 'string', 'enum': ['CE', 'PE']}, 'Call (CE) or put (PE).'),
    'from_date': (DATE, 'First day, inclusive.'),
    'to_date': (DATE, 'Last day, inclusive.'),
    'day': (DATE, _CALENDAR_YEARS),
}


def _query(name: str, schema: dict[str, Any], description: str, required: bool = False) -> dict[str, Any]:
    return {'name': name, 'in': 'query', 'required': required, 'schema': schema, 'description': description}


@dataclass(frozen=True)
class Operation:
    """What the URL map and the TypedDicts cannot say about a route.

    Attributes:
        data: TypedDict of the 200 body, or of its `data` member when `envelope` is set. `str` is a text/plain body.
        errors: Error statuses besides 401, which every route that needs the API key can return.
        envelope: 'cached' (success, data, cache_hit, timestamp), 'plain' (the same without cache_hit) or None.
        unhealthy: The route answers 503 with the same body shape as its 200.
    """
    tag: str
    summary: str
    data: Any
    errors: tuple[int, ...] = ()
    envelope: str | None = 'cached'
    query: tuple[dict[str, Any], ...] = ()
    body: Any = None
    description: str = ''
    unhealthy: bool = False


_OPTION_ERRORS = (400, 404, 500, 503)
_OHLC_ERRORS = (400, 404, 429, 500, 503)
_INTRADAY = f'At most {MAX_INTRADAY_DAYS} days of intraday candles per request.'

_PAST_OPTION = (
    f"For {', '.join(CONTRACTS)}, from {FIRST_OPTION_DAY.year} on. At most {MAX_DAYS} days per request, finished days "
    "only, two requests at a time. Dhan's data reaches 10 strikes from the market for the nearest weekly and monthly "
    "expiry and 3 strikes for the two after them (10 until 25 November 2025). FINNIFTY and SENSEX contracts are "
    "covered only while they are the nearest expiry, because Dhan's data for later ones can be another contract's. "
    "`gaps` lists every period without data or trades and why (`to` is exclusive); prices are never filled in. "
    "Volatility (in percent) and greeks are computed from the close, and null where that is not possible: a price "
    "below the exercise value, or an index that has stopped for the day.")

_MARKET_HOURS = (
    'Hours are continuous trading in IST; the pre-open and closing auctions are not included. Since 7 December 2026, '
    'index contracts stop at 15:30 on their expiry day, before the derivatives close. A day with a special session, '
    'such as Muhurat trading, is a trading day; its hours are null until the exchanges announce them.')

OPERATIONS = {
    'option_chain.get_option_chain_current_expiry': Operation(
        'option_chain', 'Option chain with greeks for the nearest expiry', OptionChain, _OPTION_ERRORS),
    'option_chain.get_option_chain_specific_expiry': Operation(
        'option_chain', 'Option chain with greeks for an expiry', OptionChain, _OPTION_ERRORS),
    'option_chain.get_strike_by_delta': Operation(
        'option_chain', 'Strike whose delta is closest to a target', StrikeByDelta, _OPTION_ERRORS),
    'option_chain.get_expiry_dates': Operation(
        'option_chain', 'Available expiry dates', ExpiryDates, _OPTION_ERRORS),
    'option_chain.get_underlying_price': Operation(
        'option_chain', 'Spot price of the underlying', UnderlyingPrice, _OPTION_ERRORS,
        description='Read from the cached option chain, so it can be up to CACHE_OPTION_CHAIN_TTL seconds old.'),
    'symbols.search_symbols': Operation(
        'option_chain', 'Search the symbols the other routes accept', SymbolSearch, (400, 500), query=(
            _query('q', {'type': 'string'}, 'Prefix of the symbol or name.'),
            _query('type', {'type': 'string', 'enum': [INDEX, STOCK]}, 'Only indices or only stocks.'),
            _query('limit', {'type': 'integer', 'minimum': 1, 'maximum': MAX_RESULTS, 'default': MAX_RESULTS},
                   'Maximum number of results.'),
        )),
    'ohlc.get_daily_ohlc': Operation(
        'ohlc_data', 'Daily candles', Ohlc, _OHLC_ERRORS, query=(
            _query('from_date', DATE, 'First day, inclusive. Default: 30 days ago.'),
            _query('to_date', DATE, 'Last day, inclusive. Default: today.'),
        )),
    'ohlc.get_intraday_ohlc': Operation(
        'ohlc_data', 'Intraday candles', Ohlc, _OHLC_ERRORS, description=_INTRADAY, query=(
            _query('interval', {'type': 'string', 'enum': list(INTRADAY_INTERVALS)}, 'Candle size in minutes.',
                   required=True),
            _query('from_date', DATE, 'First day, inclusive. Default: the same day as to_date.'),
            _query('to_date', DATE, 'Last day, inclusive. Default: today.'),
        )),
    'ohlc.get_historical_ohlc': Operation(
        'ohlc_data', 'Candles between two dates', Ohlc, _OHLC_ERRORS, description=_INTRADAY, query=(
            _query('interval', {'type': 'string', 'enum': [DAILY, *INTRADAY_INTERVALS], 'default': DAILY},
                   'Daily candles, or a candle size in minutes.'),
        )),
    'past_option.get_past_option': Operation(
        'ohlc_data', 'Past candles with greeks for one option contract', PastOption, _OHLC_ERRORS,
        description=_PAST_OPTION, query=(
            _query('from_date', DATE, 'First day, inclusive. Default: the same day as to_date.'),
            _query('to_date', DATE, "Last day, inclusive. Default: the contract's last finished trading day."),
            _query('interval', {'type': 'string', 'enum': list(INTERVALS), 'default': DEFAULT_INTERVAL},
                   'Candle size in minutes.'),
        )),
    'market.get_market_status': Operation(
        'market_calendar', 'Whether the market is open now', MarketStatus, (404, 500), description=_MARKET_HOURS),
    'market.get_market_day': Operation(
        'market_calendar', 'Whether the market trades on a date', MarketDay, (400, 404, 500),
        description=_MARKET_HOURS),
    'market.get_market_holidays': Operation(
        'market_calendar', 'Weekday holidays and special sessions of a year', MarketHolidays, (400, 404, 500), query=(
            _query('year', {'type': 'integer', 'examples': [LAST_DAY.year]},
                   f'{_CALENDAR_YEARS} Default: the current year.'),
        )),
    'auth.get_token_status': Operation(
        'authentication', 'Token status', TokenStatus, (500,), 'plain'),
    'auth.save_manual_token': Operation(
        'authentication', 'Store a token you generated on web.dhan.co', SavedToken, (400, 403, 500), 'plain',
        body=ManualTokenRequest, description='The token is checked against Dhan first. `expires_hours` (default 24) is '
        'must be positive and is only used when the token carries no readable expiry.'),
    'auth.test_renewal': Operation(
        'authentication', 'Generate a new token now via TOTP + PIN', RenewedToken, (400, 403, 500), 'plain',
        description='Replaces the active token: Dhan invalidates the previous one. Dhan allows one generation every '
        '2 minutes.'),
    'auth.initiate_oauth': Operation(
        'authentication', "Start Dhan's API key & secret consent flow", ConsentStarted, (400, 403, 500), 'plain'),
    'auth.complete_oauth': Operation(
        'authentication', 'Complete the consent flow with the tokenId from the redirect', ConsentCompleted,
        (400, 403, 500), 'plain', body=CompleteOauthRequest),
    'auth.refresh_token': Operation(
        'authentication', 'Start a consent flow regardless of the current token', RefreshStarted,
        (400, 403, 500), 'plain'),
    'auth.validate_token': Operation(
        'authentication', 'Check a token against Dhan without storing it', TokenValidation, (400, 403, 500), 'plain',
        body=ValidateTokenRequest),
    'auth.test_notification': Operation(
        'authentication', 'Send a test message on all notification channels', Message, (403, 500), 'plain'),
    'auth.send_token_reminder': Operation(
        'authentication', 'Send the token reminder now', ReminderSent, (403, 500), 'plain'),
    'health.health_check': Operation(
        'monitoring', 'Service health', Health, envelope=None, unhealthy=True),
    'health.readiness_check': Operation(
        'monitoring', 'Readiness probe', Readiness, envelope=None, unhealthy=True),
    'health.liveness_check': Operation(
        'monitoring', 'Liveness probe', Liveness, envelope=None),
    'health.get_metrics': Operation(
        'monitoring', 'Service metrics, including token state', Metrics, (500,), None),
    'health.get_prometheus_metrics': Operation(
        'monitoring', 'Service metrics in the Prometheus text format', str, (500,), None),
    'root': Operation(
        'monitoring', 'Service info and endpoint index', ServiceInfo, (500,), None),
}

_PRIMITIVES = {str: 'string', int: 'integer', float: 'number', bool: 'boolean', NoneType: 'null'}


def openapi_path(rule: str) -> str:
    """'/ohlc/daily/<symbol>' -> '/ohlc/daily/{symbol}'"""
    return re.sub(r'<(?:[^:<>]+:)?([^<>]+)>', r'{\1}', rule)


# `demo` is the only bool that needs explaining wherever it appears
_DEMO_FIELD = {'type': 'boolean', 'description': 'Only sent by a demo gateway: the data is made up.'}


def _schema(hint: Any, schemas: dict[str, Any]) -> dict[str, Any]:
    """JSON Schema for a type hint; TypedDicts are added to `schemas` and referenced."""
    if hint is Any:
        return {}
    if hint in _PRIMITIVES:
        return {'type': _PRIMITIVES[hint]}
    if is_typeddict(hint):
        if hint.__name__ not in schemas:
            schemas[hint.__name__] = {}  # reserves the name, so a recursive type terminates
            schemas[hint.__name__] = _object({name: _DEMO_FIELD if name == 'demo' else _schema(value, schemas)
                                              for name, value in get_type_hints(hint).items()},
                                             required=hint.__required_keys__)
        return _ref(hint.__name__)

    origin, args = get_origin(hint), get_args(hint)
    if origin is list:
        return {'type': 'array', 'items': _schema(args[0], schemas)}
    if origin is dict:
        return {'type': 'object', 'additionalProperties': _schema(args[1], schemas)}
    if origin is Literal:
        return {'type': 'string', 'enum': list(args)}
    if origin in (Union, UnionType) and all(arg in _PRIMITIVES for arg in args):
        return {'type': [_PRIMITIVES[arg] for arg in args]}
    raise TypeError(f"No JSON Schema for {hint!r}")


def _object(properties: dict[str, Any], required: Any = None) -> dict[str, Any]:
    schema = {'type': 'object', 'properties': properties}
    names = [name for name in properties if required is None or name in required]
    return {**schema, 'required': names} if names else schema


def _ref(name: str) -> dict[str, str]:
    return {'$ref': f'#/components/schemas/{name}'}


def _json(description: str, schema: dict[str, Any]) -> dict[str, Any]:
    return {'description': description, 'content': {'application/json': {'schema': schema}}}


def _success_schema(operation: Operation, marked: bool, schemas: dict[str, Any]) -> dict[str, Any]:
    data = _schema(operation.data, schemas)
    if operation.envelope is None:
        return data
    properties = {'success': {'type': 'boolean'}, 'data': data, 'timestamp': {'type': 'number'}}
    if operation.envelope == 'cached':
        properties['cache_hit'] = {'type': 'boolean', 'description': "The data came from the gateway's cache."}
    required = list(properties)
    if marked:
        properties['demo'] = _DEMO_FIELD
    name = f'{operation.data.__name__}Response'
    schemas[name] = _object(properties, required)
    return _ref(name)


def _operation(endpoint: str, path: str, schemas: dict[str, Any]) -> dict[str, Any]:
    operation = OPERATIONS[endpoint]
    success = _success_schema(operation, is_marked(endpoint), schemas)
    if operation.data is str:
        responses = {'200': {'description': 'Success', 'content': {'text/plain': {'schema': success}}}}
    else:
        responses = {'200': _json('Success', success)}
    if operation.unhealthy:
        responses['503'] = _json('Not healthy; the body has the same shape.', success)
    open_path = path in OPEN_PATHS
    for status in sorted((*operation.errors, *(() if open_path else (401,)))):
        responses[str(status)] = _json(ERRORS[status], _schema(Error, schemas))
        if status == 429:
            responses['429']['headers'] = {'Retry-After': {'description': 'Seconds until a retry can succeed.',
                                                           'schema': {'type': 'integer'}}}

    result = {
        'operationId': endpoint.rpartition('.')[2],
        'tags': [operation.tag],
        'summary': operation.summary,
        'parameters': [
            {'name': name, 'in': 'path', 'required': True, 'schema': PATH_PARAMETERS[name][0],
             'description': PATH_PARAMETERS[name][1]}
            for name in re.findall(r'{(\w+)}', path)
        ] + list(operation.query),
        'responses': responses,
    }
    if operation.description:
        result['description'] = operation.description
    if operation.body:
        result['requestBody'] = {'required': True, 'content': {
            'application/json': {'schema': _schema(operation.body, schemas)}}}
    if open_path:
        result['security'] = []
    return result


def build_spec(url_map: Any, demo: bool = False) -> dict[str, Any]:
    """OpenAPI document for every JSON route in a Flask URL map."""
    schemas: dict[str, Any] = {}
    paths: dict[str, Any] = {}
    for rule in url_map.iter_rules():
        if rule.endpoint.partition('.')[0] in UNDOCUMENTED:
            continue
        path = openapi_path(rule.rule)
        for method in rule.methods - {'HEAD', 'OPTIONS'}:
            paths.setdefault(path, {})[method.lower()] = _operation(rule.endpoint, path, schemas)

    return {
        'openapi': '3.1.0',
        'info': {
            'title': 'dhan-gateway (demo: made-up prices)' if demo else 'dhan-gateway',
            'version': __version__,
            'description': "Self-hosted REST gateway for the DhanHQ v2 API: NSE/BSE option chains with greeks, "
                           "strike by delta, expiries and OHLC candles. Unofficial: not affiliated with or endorsed "
                           "by Dhan.",
            'license': {'name': 'MIT', 'identifier': 'MIT'},
        },
        'externalDocs': {'url': 'https://github.com/n1ftyn1k/dhan-gateway#readme'},
        'servers': [{'url': '/'}],
        'tags': [{'name': name, 'description': description} for name, description in TAGS.items()],
        'security': [{'ApiKeyHeader': []}, {'BearerToken': []}],
        'paths': paths,
        'components': {
            'schemas': schemas,
            'securitySchemes': {
                'ApiKeyHeader': {'type': 'apiKey', 'in': 'header', 'name': 'X-API-Key',
                                 'description': "The gateway's GATEWAY_API_KEY."},
                'BearerToken': {'type': 'http', 'scheme': 'bearer',
                                'description': 'The same GATEWAY_API_KEY, as a bearer token.'},
            },
        },
    }


def endpoint_index(spec: dict[str, Any]) -> dict[str, dict[str, str]]:
    """{tag: {'GET /path': summary}} for the service info at /."""
    index: dict[str, dict[str, str]] = {name: {} for name in TAGS}
    for path, item in spec['paths'].items():
        for method, operation in item.items():
            index[operation['tags'][0]][f'{method.upper()} {path}'] = operation['summary']
    return index
