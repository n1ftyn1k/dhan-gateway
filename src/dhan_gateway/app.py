"""
dhan-gateway - main Flask application.

Centralizes DhanHQ broker API access behind one process that owns the access
token, renews it, caches responses and rate-limits upstream calls.
"""

import argparse
import errno
import importlib.util
import logging
import os
import socket
import sys
import time
from datetime import timedelta

from dhan_gateway import __version__
from dhan_gateway.config import DEMO_API_KEY, ConfigError, get_config, setup_logging

config = get_config()

logger = logging.getLogger('dhan_gateway')


def create_app(start_scheduler: bool = True):
    """Create and configure the Flask application.

    Raises:
        ConfigError: if GATEWAY_API_KEY, FLASK_SECRET_KEY or DHANHQ_CLIENT_ID is missing/unsafe.
    """
    config.validate_server_config()

    from flask import Flask, g, jsonify, request

    from dhan_gateway import demo
    from dhan_gateway.cache_manager import cache_manager
    from dhan_gateway.database import init_database, test_database_connection
    from dhan_gateway.market_calendar import ignored_settings
    from dhan_gateway.openapi import build_spec, endpoint_index
    from dhan_gateway.routes.auth import auth_bp
    from dhan_gateway.routes.auth_manual import manual_auth_bp
    from dhan_gateway.routes.docs import docs_bp
    from dhan_gateway.routes.health import health_bp
    from dhan_gateway.routes.market import market_bp
    from dhan_gateway.routes.ohlc import ohlc_bp
    from dhan_gateway.routes.option_chain import option_chain_bp
    from dhan_gateway.routes.past_option import past_option_bp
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

    if ignored := ignored_settings():
        logger.warning(f"MARKET_EXTRA_* dates outside the market calendar are ignored: {', '.join(ignored)}")

    app.before_request(require_api_key)
    if config.DEMO:
        logger.warning("Demo mode: all prices are made up, nothing is sent to Dhan")
        app.before_request(demo.block_token_actions)
        app.after_request(demo.mark_response)

    app.register_blueprint(option_chain_bp)
    app.register_blueprint(ohlc_bp)
    app.register_blueprint(past_option_bp)
    app.register_blueprint(symbols_bp)
    app.register_blueprint(market_bp)
    app.register_blueprint(auth_bp)
    app.register_blueprint(manual_auth_bp)
    app.register_blueprint(health_bp)
    app.register_blueprint(docs_bp)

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
        response.headers['X-Content-Type-Options'] = 'nosniff'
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
            'endpoints': endpoint_index(spec),
            'authentication_status': {
                'has_valid_token': token_status.get('is_valid', False),
                'requires_refresh': token_status.get('requires_refresh', True),
                'oauth_configured': token_status.get('oauth_configured', False)
            },
            'supported_symbols': ['NIFTY', 'BANKNIFTY', 'SENSEX', 'FINNIFTY'],
            'rate_limit': "per DhanHQ API category (option chain, data, quote); see docs/configuration.md",
            'documentation': 'https://github.com/n1ftyn1k/dhan-gateway#readme',
            'api_docs': '/docs'
        }), 200

    spec = app.extensions['openapi'] = build_spec(app.url_map, demo=config.DEMO)

    logger.info("dhan-gateway initialized successfully")

    return app


def gunicorn_args(demo: bool = False) -> list:
    """gunicorn command line.

    One worker, always: the scheduler lives in the worker process, and a second
    worker would run a second scheduler and double-fire the token renewal.
    The access log format omits the query string and referer, which can carry
    the consent flow's tokenId.
    """
    arguments = [
        '--workers', '1',
        '--threads', os.getenv('GUNICORN_THREADS', '4'),
        '--bind', f'{config.SERVICE_HOST}:{config.SERVICE_PORT}',
        '--timeout', '120',
        '--access-logfile', '-',
        '--access-logformat', '%(h)s %(t)s "%(m)s %(U)s %(H)s" %(s)s %(b)s "%(a)s"',
        '--error-logfile', '-',
    ]
    if demo:
        from gunicorn import config as gunicorn_config
        # Since 25.1 every gunicorn of a user replaces the same control socket: leave a real gateway's alone
        if 'control_socket_disable' in gunicorn_config.make_settings():
            arguments.append('--no-control-socket')
    return [*arguments, 'dhan_gateway.demo_wsgi:app' if demo else 'dhan_gateway.wsgi:app']


DEMO_BANNER = """
DEMO MODE: all prices are made up. Nothing is sent to Dhan, and your .env credentials are not used.

  API key:   {key}
  API docs:  {url}/docs   (sign in with the key above)
  Try:       curl -H "X-API-Key: {key}" {url}/api/v1/option-chain/NIFTY

The first chain takes a few seconds: the gateway keeps to Dhan's rate limit here too. The next ones come from the cache.
"""


def _port_in_use(host: str, port: int) -> bool:
    try:
        family, kind, protocol, _, address = socket.getaddrinfo(host.strip('[]'), port, type=socket.SOCK_STREAM)[0]
        with socket.socket(family, kind, protocol) as probe:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            probe.bind(address)
    except OSError as e:
        return e.errno == errno.EADDRINUSE  # gunicorn reports any other problem
    return False


def main(argv: list[str] | None = None) -> None:
    """Console entry point (`dhan-gateway`): validate config, then exec gunicorn."""
    parser = argparse.ArgumentParser(prog='dhan-gateway', description='Self-hosted REST gateway for the DhanHQ v2 API. '
                                     'Settings come from the environment or a .env file.')
    parser.add_argument('--demo', action='store_true', help='serve made-up prices, without a Dhan account or settings')
    demo = parser.parse_args(argv).demo

    # A demo replaces these settings and checks its own
    if not demo:
        try:
            config.validate_server_config()
        except ConfigError as e:
            print(f"dhan-gateway: {e}", file=sys.stderr)
            sys.exit(2)

    if importlib.util.find_spec('gunicorn') is None:
        print('dhan-gateway: the server needs extra packages: pip install "dhan-gateway[server]"', file=sys.stderr)
        sys.exit(2)

    if demo:
        host, port = config.SERVICE_HOST, config.SERVICE_PORT
        if _port_in_use(host, port):
            print(f"dhan-gateway: port {port} is already in use, maybe by a real gateway. Choose another one:\n"
                  "  SERVICE_PORT=5903 dhan-gateway --demo", file=sys.stderr)
            sys.exit(2)
        url = f"http://{'127.0.0.1' if host == '0.0.0.0' else host}:{port}"
        print(DEMO_BANNER.format(key=DEMO_API_KEY, url=url), flush=True)

    os.execvp(sys.executable, [sys.executable, '-m', 'gunicorn', *gunicorn_args(demo)])


if __name__ == '__main__':
    main()
