"""Regression tests for the v0.1 security review."""
import http.server
import logging
import threading

import pytest

from dhan_gateway.config import Config, ConfigError, setup_logging
from tests.conftest import TEST_API_KEY


@pytest.fixture
def local_http_server():
    """A real HTTP endpoint on loopback, so urllib3 does its real request logging."""
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            body = b'{"status": "error", "message": "Invalid PIN"}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    thread.join()


class TestDebugLoggingDoesNotLeak:
    @pytest.fixture(autouse=True)
    def restore_logging(self):
        loggers = [logging.getLogger(name) for name in ("", "dhan_gateway", "urllib3", "requests")]
        levels = [logger.level for logger in loggers]
        yield
        for logger, level in zip(loggers, levels, strict=True):
            logger.setLevel(level)

    def test_renewal_at_debug_keeps_pin_and_totp_out_of_logs(self, monkeypatch, caplog, local_http_server):
        from dhan_gateway import token_manager as tm

        monkeypatch.setattr(Config, "LOG_LEVEL", "DEBUG")
        monkeypatch.setattr(Config, "DHANHQ_PIN", "135790")
        monkeypatch.setattr(tm, "GENERATE_TOKEN_URL", f"{local_http_server}/app/generateAccessToken")
        monkeypatch.setattr(tm, "generate_current_totp", lambda: {"success": True, "code": "246802"})
        setup_logging()
        caplog.set_level(logging.NOTSET)

        result = tm.TokenManager().renew_token()

        assert result["success"] is False and result["terminal"] is True
        assert logging.getLogger("dhan_gateway").isEnabledFor(logging.DEBUG)
        assert "135790" not in caplog.text
        assert "246802" not in caplog.text
        assert "generateAccessToken?" not in caplog.text

    def test_log_level_applies_to_gateway_logger_only(self, monkeypatch):
        monkeypatch.setattr(Config, "LOG_LEVEL", "DEBUG")
        setup_logging()
        assert logging.getLogger("dhan_gateway").level == logging.DEBUG
        assert logging.getLogger().level > logging.DEBUG
        for name in ("urllib3", "requests"):
            assert logging.getLogger(name).level == logging.WARNING


class TestAccessLog:
    def test_gunicorn_access_log_has_no_query_string_or_referer(self):
        from dhan_gateway.app import gunicorn_args
        args = gunicorn_args()
        log_format = args[args.index("--access-logformat") + 1]
        assert "%(U)s" in log_format
        for leaky in ("%(r)s", "%(q)s", "%(f)s"):
            assert leaky not in log_format
        assert args[args.index("--workers") + 1] == "1"


class TestStartupValidation:
    def test_short_api_key_is_refused(self, monkeypatch):
        monkeypatch.setattr(Config, "GATEWAY_API_KEY", "short-key")
        with pytest.raises(ConfigError, match="at least 32 characters"):
            Config.validate_server_config()

    @pytest.mark.parametrize("value", ["7:15am", "25:00", "07:60", "0715", ""])
    def test_bad_renewal_time_is_refused(self, monkeypatch, value):
        monkeypatch.setattr(Config, "AUTO_RENEWAL_TIME", value)
        with pytest.raises(ConfigError, match="AUTO_RENEWAL_TIME"):
            Config.validate_server_config()

    @pytest.mark.parametrize("value", ["150;180", "abc", "", "150,-1"])
    def test_bad_backoff_is_refused(self, monkeypatch, value):
        from dhan_gateway.config import parse_backoff
        monkeypatch.setattr(Config, "AUTO_RENEWAL_BACKOFF_SECONDS", parse_backoff(value))
        with pytest.raises(ConfigError, match="AUTO_RENEWAL_BACKOFF_SECONDS"):
            Config.validate_server_config()

    def test_valid_config_passes(self):
        Config.validate_server_config()

    def test_secure_cookie_and_auto_renewal_defaults(self, tmp_path):
        import subprocess
        import sys

        from tests.test_config import _clean_env
        code = (
            "from dhan_gateway.config import Config; "
            "print(Config.SESSION_COOKIE_SECURE, Config.AUTO_RENEWAL_ENABLED)"
        )

        def run(**env):
            proc = subprocess.run([sys.executable, "-c", code], env=_clean_env(**env), cwd=tmp_path,
                                  capture_output=True, text=True, timeout=60)
            assert proc.returncode == 0, proc.stderr
            return proc.stdout.strip()

        assert run() == "False False"
        assert run(SERVICE_PUBLIC_URL="https://dhan.example.com") == "True False"
        assert run(DHANHQ_TOTP_SECRET="ABCDEFGH", DHANHQ_PIN="000000") == "False True"
        assert run(DHANHQ_TOTP_SECRET="ABCDEFGH", DHANHQ_PIN="000000", AUTO_RENEWAL_ENABLED="false") == "False False"
        assert run(AUTO_RENEWAL_BACKOFF_SECONDS="garbage") == "False False"


class TestSession:
    def _login(self, client):
        assert client.post("/auth/login", data={"api_key": TEST_API_KEY}).status_code == 302

    def test_session_dies_when_api_key_is_rotated(self, client, monkeypatch):
        self._login(client)
        assert client.get("/auth/manual").status_code == 200
        monkeypatch.setattr(Config, "GATEWAY_API_KEY", "rotated-" + "x" * 32)
        assert client.get("/auth/manual").status_code == 302
        assert client.get("/auth/manual/status.json").status_code == 401

    def test_session_lifetime_is_12_hours(self, app):
        assert app.permanent_session_lifetime.total_seconds() == 12 * 3600

    def test_logout_requires_post(self, client):
        self._login(client)
        assert client.get("/auth/logout").status_code in (401, 405)
        assert client.get("/auth/manual").status_code == 200
        assert client.post("/auth/logout").status_code == 302
        assert client.get("/auth/manual").status_code == 302

    def test_auth_pages_send_hardening_headers(self, client):
        self._login(client)
        for path in ("/auth/login", "/auth/manual", "/auth/manual/status.json"):
            headers = client.get(path).headers
            assert headers["Cache-Control"] == "no-store"
            assert headers["X-Frame-Options"] == "DENY"
            assert "frame-ancestors 'none'" in headers["Content-Security-Policy"]
            assert headers["Referrer-Policy"] == "no-referrer"


class TestConsentCallback:
    def test_callback_without_initiated_flow_is_rejected(self, client, monkeypatch):
        from dhan_gateway.routes import auth_manual
        called = []
        monkeypatch.setattr(auth_manual.token_manager, "complete_oauth_flow", lambda t: called.append(t))
        client.post("/auth/login", data={"api_key": TEST_API_KEY})

        resp = client.get("/auth/callback?tokenId=attacker-token")

        assert resp.status_code == 400
        assert called == []

    def test_callback_after_initiate_is_accepted_once(self, client, monkeypatch):
        from dhan_gateway.routes import auth_manual
        monkeypatch.setattr(auth_manual.token_manager, "initiate_oauth_flow",
                            lambda: {"success": True, "auth_url": "https://auth.dhan.co/login/consentApp-login?x=1"})
        monkeypatch.setattr(auth_manual.token_manager, "complete_oauth_flow",
                            lambda t: {"success": True, "client_name": "TEST", "expires_at": "x"})
        client.post("/auth/login", data={"api_key": TEST_API_KEY})

        assert client.get("/auth/initiate").status_code == 302
        assert client.get("/auth/callback?tokenId=abc").status_code == 200
        assert client.get("/auth/callback?tokenId=abc").status_code == 400

    def test_token_for_another_client_id_is_rejected(self, monkeypatch):
        from unittest.mock import MagicMock, patch

        from dhan_gateway import token_manager as tm
        monkeypatch.setattr(Config, "DHANHQ_API_KEY", "app-id")
        monkeypatch.setattr(Config, "DHANHQ_API_SECRET", "app-secret")
        response = MagicMock(status_code=200)
        response.json.return_value = {"accessToken": "eyJ.other", "dhanClientId": "9999999999"}
        with patch.object(tm.requests, "post", return_value=response), patch.object(tm, "save_token") as save:
            result = tm.TokenManager().complete_oauth_flow("token-id")
        assert result["success"] is False
        save.assert_not_called()


class TestHealthIsReadOnly:
    def test_health_does_not_touch_the_token(self, client, monkeypatch):
        from dhan_gateway.routes import health

        def boom():
            raise AssertionError("/health must not read token status")

        monkeypatch.setattr(health.token_manager, "get_status", boom)
        resp = client.get("/health")
        assert resp.status_code == 200
        assert "token_manager" not in resp.get_json()["components"]

    def test_status_poll_does_not_write_last_used(self, client, auth_headers):
        from dhan_gateway import database
        database.save_token("eyJ.readonly", "1000000001")
        client.get("/api/v1/auth/status", headers=auth_headers)
        client.get("/metrics", headers=auth_headers)
        db = database.get_db_session()
        try:
            token = db.query(database.DhanHQToken).filter(database.DhanHQToken.is_active.is_(True)).one()
            assert token.last_used is None
        finally:
            db.close()
