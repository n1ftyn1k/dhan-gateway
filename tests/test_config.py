"""Startup validation and configuration defaults."""
import os
import subprocess
import sys

import pytest

from dhan_gateway.config import Config, ConfigError


def _clean_env(**overrides):
    """Environment without any gateway settings (PATH etc. preserved)."""
    prefixes = ("DHANHQ_", "GATEWAY_", "FLASK_", "DATABASE_", "REDIS_", "NOTIFY_", "AUTO_RENEWAL_", "CORS_")
    env = {k: v for k, v in os.environ.items() if not k.startswith(prefixes)}
    env.update(overrides)
    return env


class TestStartupRefusal:
    def test_refuses_without_api_key(self, monkeypatch):
        from dhan_gateway.app import create_app
        monkeypatch.setattr(Config, "GATEWAY_API_KEY", None)
        with pytest.raises(ConfigError, match="GATEWAY_API_KEY"):
            create_app(start_scheduler=False)

    @pytest.mark.parametrize("secret", [None, "", "dhanhq-api-service-secret-key"])
    def test_refuses_missing_or_default_secret_key(self, monkeypatch, secret):
        from dhan_gateway.app import create_app
        monkeypatch.setattr(Config, "SECRET_KEY", secret)
        with pytest.raises(ConfigError, match="FLASK_SECRET_KEY"):
            create_app(start_scheduler=False)

    def test_refuses_without_client_id(self, monkeypatch):
        monkeypatch.setattr(Config, "DHANHQ_CLIENT_ID", None)
        with pytest.raises(ConfigError, match="DHANHQ_CLIENT_ID"):
            Config.validate_server_config()

    def test_console_script_exits_with_clear_message(self, tmp_path):
        proc = subprocess.run(
            [sys.executable, "-m", "dhan_gateway.app"],
            env=_clean_env(DHANHQ_CLIENT_ID="1000000001", FLASK_SECRET_KEY="x" * 32),
            cwd=tmp_path, capture_output=True, text=True, timeout=60,
        )
        assert proc.returncode == 2
        assert "GATEWAY_API_KEY is required" in proc.stderr
        assert "Traceback" not in proc.stderr


class TestDefaults:
    def test_import_never_raises_and_defaults_to_sqlite(self, tmp_path):
        code = (
            "from dhan_gateway.config import Config; "
            "print(Config.DATABASE_URL); print(Config.REDIS_URL); print(Config.TIMEZONE); print(Config.CORS_ORIGINS)"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code], env=_clean_env(), cwd=tmp_path, capture_output=True, text=True, timeout=60
        )
        assert proc.returncode == 0, proc.stderr
        database_url, redis_url, tz, cors = proc.stdout.split("\n")[:4]
        assert database_url == "sqlite:///./data/dhan_gateway.db"
        assert redis_url == "None"
        assert tz == "Asia/Kolkata"
        assert cors == "[]"
