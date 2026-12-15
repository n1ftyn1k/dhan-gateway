"""
Request authentication for dhan-gateway.

Every route except the container probes requires the gateway API key, sent as
`X-API-Key: <key>` or `Authorization: Bearer <key>`. The browser pages (/auth/
and the API documentation) additionally accept a signed session cookie obtained
at /auth/login.
The session cookie is deliberately NOT accepted on /api/ routes, so a browser
that is logged in to the token page cannot be tricked into API calls (CSRF).
The session stores an HMAC of the API key, so rotating the key ends every
browser session.
"""

import hashlib
import hmac
import time

from flask import jsonify, redirect, request, session

from dhan_gateway.config import get_config

config = get_config()

OPEN_PATHS = frozenset({'/health', '/liveness', '/ready', '/auth/login'})
BROWSER_BLUEPRINTS = frozenset({'manual_auth', 'docs'})
SESSION_FLAG = 'gateway_authenticated'


def api_key_matches(candidate: str | None) -> bool:
    """Constant-time comparison against GATEWAY_API_KEY."""
    expected = config.GATEWAY_API_KEY
    if not candidate or not expected:
        return False
    return hmac.compare_digest(candidate.encode(), expected.encode())


def session_proof() -> str:
    """Value stored in the session at login; changes whenever GATEWAY_API_KEY does."""
    return hmac.new(
        (config.SECRET_KEY or '').encode(), (config.GATEWAY_API_KEY or '').encode(), hashlib.sha256
    ).hexdigest()


def session_is_valid() -> bool:
    proof = session.get(SESSION_FLAG)
    return isinstance(proof, str) and hmac.compare_digest(proof, session_proof())


def _supplied_key() -> str | None:
    key = request.headers.get('X-API-Key')
    if key:
        return key
    scheme, _, value = request.headers.get('Authorization', '').partition(' ')
    if scheme.lower() == 'bearer':
        return value.strip()
    return None


def require_api_key():
    """Flask before_request hook: reject unauthenticated requests."""
    if request.path in OPEN_PATHS:
        return None
    # CORS preflights carry no credentials
    if request.method == 'OPTIONS' and config.CORS_ORIGINS:
        return None
    if api_key_matches(_supplied_key()):
        return None

    if request.blueprint in BROWSER_BLUEPRINTS:
        if session_is_valid():
            return None
        if not request.path.endswith('.json'):
            return redirect('/auth/login?next=/docs' if request.path == '/docs' else '/auth/login')

    return jsonify({
        'success': False,
        'error': 'Unauthorized',
        'message': 'Send the gateway API key as "X-API-Key: <key>" or "Authorization: Bearer <key>"',
        'timestamp': time.time()
    }), 401
