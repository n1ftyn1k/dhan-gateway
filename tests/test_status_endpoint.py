"""Tests for /auth/manual/status.json response shape."""
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest


@pytest.fixture
def app():
    """Minimal Flask app with only the manual_auth blueprint - no DB/Redis/scheduler."""
    from flask import Flask

    from dhan_gateway.routes.auth_manual import manual_auth_bp
    app = Flask(__name__)
    app.config['TESTING'] = True
    app.register_blueprint(manual_auth_bp)
    return app


@pytest.fixture
def client(app):
    return app.test_client()


class TestStatusEndpoint:
    @patch('dhan_gateway.routes.auth_manual.token_manager')
    def test_status_returns_expected_shape_when_active(self, mock_tm, client):
        future = datetime.now(timezone.utc) + timedelta(hours=18)
        mock_tm.get_status.return_value = {
            "has_token": True,
            "is_valid": True,
            "expires_at": future.isoformat(),
            "minutes_until_expiry": 1080,
            "requires_refresh": False,
            "auth_method": "auto_renewed",
            "last_renewed_at": datetime.now(timezone.utc).isoformat(),
            "renewal_count": 5,
            "last_renewal_result": "success",
        }
        resp = client.get('/auth/manual/status.json')
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["success"] is True
        d = data["data"]
        assert d["has_token"] is True
        assert d["is_valid"] is True
        assert "expires_at_utc" in d
        assert "expires_at_ist" in d
        assert d["seconds_until_expiry"] > 0
        assert 0 <= d["progress_pct"] <= 100
        assert d["status_badge"] in ("active", "expiring_soon", "critical", "expired")
        assert d["renewal_count"] == 5
        assert d["last_renewal_result"] == "success"

    @patch('dhan_gateway.routes.auth_manual.token_manager')
    def test_status_returns_expired_badge(self, mock_tm, client):
        past = datetime.now(timezone.utc) - timedelta(hours=1)
        mock_tm.get_status.return_value = {
            "has_token": True,
            "is_valid": False,
            "expires_at": past.isoformat(),
            "minutes_until_expiry": -60,
            "requires_refresh": True,
            "auth_method": "oauth",
            "last_renewed_at": None,
            "renewal_count": 0,
            "last_renewal_result": None,
        }
        resp = client.get('/auth/manual/status.json')
        data = resp.get_json()
        assert data["data"]["status_badge"] == "expired"
        assert data["data"]["seconds_until_expiry"] <= 0

    @patch('dhan_gateway.routes.auth_manual.token_manager')
    def test_status_returns_critical_badge_under_2h(self, mock_tm, client):
        future = datetime.now(timezone.utc) + timedelta(minutes=90)
        mock_tm.get_status.return_value = {
            "has_token": True,
            "is_valid": True,
            "expires_at": future.isoformat(),
            "minutes_until_expiry": 90,
            "requires_refresh": True,
            "auth_method": "auto_renewed",
            "last_renewed_at": None,
            "renewal_count": 0,
            "last_renewal_result": None,
        }
        resp = client.get('/auth/manual/status.json')
        data = resp.get_json()
        assert data["data"]["status_badge"] == "critical"

    @patch('dhan_gateway.routes.auth_manual.token_manager')
    def test_status_no_token(self, mock_tm, client):
        mock_tm.get_status.return_value = {
            "has_token": False,
            "is_valid": False,
            "expires_at": None,
            "minutes_until_expiry": None,
            "requires_refresh": True,
            "last_renewed_at": None,
            "renewal_count": 0,
            "last_renewal_result": None,
        }
        resp = client.get('/auth/manual/status.json')
        data = resp.get_json()
        assert data["data"]["has_token"] is False
        assert data["data"]["status_badge"] == "expired"
