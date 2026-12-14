"""
dhan-gateway - main Flask application.

Centralizes DhanHQ broker API access behind one process that owns the access
token, renews it, caches responses and rate-limits upstream calls.
"""

import importlib.util
import logging
import os
import sys
import time
from datetime import timedelta

from dhan_gateway import __version__
from dhan_gateway.config import ConfigError, get_config, setup_logging

config = get_config()

logger = logging.getLogger('dhan_gateway')


def create_app(start_scheduler: bool = True):
    """Create and configure the Flask application.

    Raises:
        ConfigError: if GATEWAY_API_KEY, FLASK_SECRET_KEY or DHANHQ_CLIENT_ID is missing/unsafe.
    """
    config.validate_server_config()

    from flask import Flask, g, jsonify, request

    from dhan_gateway.cache_manager import cache_manager
    from dhan_gateway.database import init_database, test_database_connection
    from dhan_gateway.routes.auth import auth_bp
    from dhan_gateway.routes.auth_manual import manual_auth_bp
    from dhan_gateway.routes.health import health_bp
    from dhan_gateway.routes.ohlc import ohlc_bp
    from dhan_gateway.routes.option_chain import option_chain_bp
    from dhan_gateway.routes.symbols import symbols_bp
    from dhan_gateway.security import require_api_key
    from dhan_gateway.token_manager import token_manager

    app = Flask(__name__)
    app.config['SECRET_KEY'] = config.SECRET_KEY
    app.config['SESSION_COOKIE_HTTPONLY'] = True
    app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
    app.config['SESSION_COOKIE_SECURE'] = config.SESSION_COOKIE_SECURE
    app.config['PERMANENT_SESSION_LIFETIME'] = timedelta(hours=12)

    setup_logging()
    logger.info(f"Starting dhan-gateway {__version__}")

    # CORS is off unless an explicit origin allowlist is configured
    if config.CORS_ORIGINS:
        from flask_cors import CORS
        CORS(app, origins=config.CORS_ORIGINS)
        logger.info(f"CORS enabled for: {', '.join(config.CORS_ORIGINS)}")

    if not init_database() or not test_database_connection():
        raise RuntimeError("Database initialization failed (check DATABASE_URL)")

    logger.info(f"Cache backend: {cache_manager.health_check().get('backend')}")

    app.before_request(require_api_key)

    app.register_blueprint(option_chain_bp)
    app.register_blueprint(ohlc_bp)
    app.register_blueprint(symbols_bp)
    app.register_blueprint(auth_bp)
    app.register_blueprint(manual_auth_bp)
    app.register_blueprint(health_bp)

    if start_scheduler:
        from dhan_gateway.scheduler import start_scheduler as _start_scheduler
        _start_scheduler()

    # Error handlers
    @app.errorhandler(404)
    def not_found(error):
        return jsonify({
            'success': False,
            'error': 'Endpoint not found',
            'message': 'The requested endpoint does not exist',
            'timestamp': time.time()
        }), 404

    @app.errorhandler(405)
    def method_not_allowed(error):
        return jsonify({
            'success': False,
            'error': 'Method not allowed',
            'message': f'Method {request.method} not allowed for this endpoint',
            'timestamp': time.time()
        }), 405

    @app.errorhandler(500)
    def internal_error(error):
        logger.error(f"Internal server error ({type(error).__name__})")
        return jsonify({
            'success': False,
            'error': 'Internal server error',
            'message': 'An unexpected error occurred',
            'timestamp': time.time()
        }), 500

    # Request logging middleware
    @app.before_request
    def before_request():
        g.request_start_time = time.time()

    @app.after_request
    def after_request(response):
        start = g.get('request_start_time')
        if start is not None:
            duration = (time.time() - start) * 1000
            logger.debug(f"{request.method} {request.path} - {response.status_code} ({duration:.2f}ms)")
        return response

    # Root endpoint
    @app.route('/', methods=['GET'])
    def root():
        """Root endpoint with service information."""
        token_status = token_manager.get_status()

        return jsonify({
            'service': 'dhan-gateway',
            'version': __version__,
            'status': 'running',
            'endpoints': {
                'option_chain': {
                    'GET /api/v1/option-chain/{symbol}': 'Get option chain for nearest expiry',
                    'GET /api/v1/option-chain/{symbol}/{expiry}': 'Get option chain for specific expiry',
                    'GET /api/v1/strike-by-delta/{symbol}/{expiry}/{delta}/{option_type}': 'Find strike by delta',
                    'GET /api/v1/expiry-dates/{symbol}': 'Get available expiry dates',
                    'GET /api/v1/underlying-price/{symbol}': 'Get current underlying price',
                    'GET /api/v1/symbols': 'Search supported underlyings (?q=prefix&type=index|stock)'
                },
                'ohlc_data': {
                    'GET /api/v1/ohlc/daily/{symbol}': 'Get daily OHLC data',
                    'GET /api/v1/ohlc/intraday/{symbol}': 'Get intraday OHLC data',
                    'GET /api/v1/ohlc/historical/{symbol}/{from_date}/{to_date}': 'Get historical OHLC data'
                },
                'authentication': {
                    'GET /api/v1/auth/status': 'Get token status',
                    'POST /api/v1/auth/manual-token': 'Save manual token',
                    'POST /api/v1/auth/test-renewal': 'Generate a new token now via TOTP + PIN',
                    'POST /api/v1/auth/initiate-oauth': 'Start OAuth flow',
                    'POST /api/v1/auth/complete-oauth': 'Complete OAuth flow',
                    'POST /api/v1/auth/refresh-token': 'Force token refresh',
                    'POST /api/v1/auth/validate-token': 'Validate token',
                    'POST /api/v1/auth/test-notification': 'Send a test notification',
                    'POST /api/v1/auth/send-token-reminder': 'Send the token reminder now'
                },
                'monitoring': {
                    'GET /health': 'Service health check',
                    'GET /metrics': 'Service metrics',
                    'GET /ready': 'Readiness check',
                    'GET /liveness': 'Liveness check'
                }
            },
            'authentication_status': {
                'has_valid_token': token_status.get('is_valid', False),
                'requires_refresh': token_status.get('requires_refresh', True),
                'oauth_configured': token_status.get('oauth_configured', False)
            },
            'supported_symbols': ['NIFTY', 'BANKNIFTY', 'SENSEX', 'FINNIFTY'],
            'rate_limit': "per DhanHQ API category (option chain, data, quote); see README",
            'documentation': 'https://github.com/n1ftyn1k/dhan-gateway#readme'
        }), 200

    logger.info("dhan-gateway initialized successfully")

    return app


def gunicorn_args() -> list:
    """gunicorn command line.

    One worker, always: the scheduler lives in the worker process, and a second
    worker would run a second scheduler and double-fire the token renewal.
    The access log format omits the query string and referer, which can carry
    the consent flow's tokenId.
    """
    return [
        '--workers', '1',
        '--threads', os.getenv('GUNICORN_THREADS', '4'),
        '--bind', f'{config.SERVICE_HOST}:{config.SERVICE_PORT}',
        '--timeout', '120',
        '--access-logfile', '-',
        '--access-logformat', '%(h)s %(t)s "%(m)s %(U)s %(H)s" %(s)s %(b)s "%(a)s"',
        '--error-logfile', '-',
        'dhan_gateway.wsgi:app',
    ]


def main():
    """Console entry point (`dhan-gateway`): validate config, then exec gunicorn."""
    try:
        config.validate_server_config()
    except ConfigError as e:
        print(f"dhan-gateway: {e}", file=sys.stderr)
        sys.exit(2)

    if importlib.util.find_spec('gunicorn') is None:
        print('dhan-gateway: the server needs extra packages: pip install "dhan-gateway[server]"', file=sys.stderr)
        sys.exit(2)

    os.execvp(sys.executable, [sys.executable, '-m', 'gunicorn', *gunicorn_args()])


if __name__ == '__main__':
    main()
