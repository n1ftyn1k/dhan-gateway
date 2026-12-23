"""Shared pytest fixtures for dhan-gateway tests.

Environment is set before any dhan_gateway import: the package reads its
configuration at import time. Nothing here talks to Dhan, Redis or Postgres.
"""
import os
import tempfile
from datetime import datetime, timedelta, timezone

import pyotp
import pytest
from flask import request

from tests.contract import check_request, check_response

TEST_API_KEY = "test-gateway-api-key-0123456789abcdef"

os.environ.update({
    "DATABASE_URL": f"sqlite:///{tempfile.mkdtemp(prefix='dhan-gateway-tests-')}/test.db",
    "REDIS_URL": "",
    "DHANHQ_CLIENT_ID": "1000000001",
    "DHANHQ_PIN": "000000",
    "DHANHQ_TOTP_SECRET": pyotp.random_base32(),
    "GATEWAY_API_KEY": TEST_API_KEY,
    "FLASK_SECRET_KEY": "test-flask-secret",
    "AUTO_RENEWAL_ENABLED": "false",
    "NOTIFY_CHANNELS": "",
    "CORS_ORIGINS": "",
    "MARKET_EXTRA_HOLIDAYS": "",
    "MARKET_EXTRA_SESSIONS": "",
    # Limiters off: tests that exercise them build their own on a fake clock
    "RATE_LIMIT_OPTION_CHAIN_SECONDS": "0",
    "RATE_LIMIT_DATA_PER_SECOND": "0",
    "RATE_LIMIT_OTHER_PER_SECOND": "0",
    "INSTRUMENTS_REFRESH": "false",
})


@pytest.fixture
def app():
    """The real application, without the background scheduler.

    Every response of a documented route, and every request it accepted, is checked against the
    OpenAPI document.
    """
    from dhan_gateway.app import create_app
    from dhan_gateway.openapi import openapi_path
    app = create_app(start_scheduler=False)
    app.config['TESTING'] = True
    spec = app.extensions['openapi']

    @app.after_request
    def check_contract(response):
        path = openapi_path(request.url_rule.rule) if request.url_rule else None
        if request.method.lower() in spec['paths'].get(path, {}):
            check_response(spec, path, request.method, response)
            if response.status_code == 200:
                # option_type is the one value accepted in a form the document leaves out (lower case)
                values = {name: value.upper() if name == 'option_type' else value
                          for name, value in request.view_args.items()}
                check_request(spec, path, request.method, values, request.args, request.get_json(silent=True))
        return response

    return app


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def auth_headers():
    return {"X-API-Key": TEST_API_KEY}


@pytest.fixture
def active_token_status():
    """Token status dict with a valid 20h-remaining token."""
    return {
        "has_token": True,
        "is_valid": True,
        "expires_at": (datetime.now(timezone.utc) + timedelta(hours=20)).isoformat(),
        "minutes_until_expiry": 1200,
        "requires_refresh": False,
        "auth_method": "auto_renewed",
        "client_id": "1000000001",
        "last_renewed_at": datetime.now(timezone.utc).isoformat(),
        "renewal_count": 12,
        "last_renewal_result": "success",
    }


@pytest.fixture
def expired_token_status():
    """Token status dict for an expired token."""
    return {
        "has_token": True,
        "is_valid": False,
        "expires_at": (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat(),
        "minutes_until_expiry": -60,
        "requires_refresh": True,
        "auth_method": "oauth",
        "client_id": "1000000001",
        "last_renewed_at": None,
        "renewal_count": 0,
        "last_renewal_result": None,
    }


@pytest.fixture
def no_token_status():
    """Token status dict when no token exists."""
    return {
        "has_token": False,
        "is_valid": False,
        "expires_at": None,
        "minutes_until_expiry": None,
        "requires_refresh": True,
        "last_renewed_at": None,
        "renewal_count": 0,
        "last_renewal_result": None,
    }
