"""`dhan-token` CLI."""
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone

import pytest

from dhan_gateway import cli, database
from dhan_gateway.config import Config
from dhan_gateway.database import DhanHQToken, init_database, save_token


@pytest.fixture(autouse=True)
def empty_store():
    assert init_database()
    db = database.get_db_session()
    db.query(DhanHQToken).delete()
    db.commit()
    db.close()


def test_status_without_token(capsys):
    assert cli.main(["status"]) == 1
    assert json.loads(capsys.readouterr().out)["has_token"] is False


def test_status_with_token_does_not_print_it(capsys):
    save_token("eyJ.secret-token", "1000000001", expires_at=datetime.now(timezone.utc) + timedelta(hours=20))
    assert cli.main(["status"]) == 0
    out = capsys.readouterr().out
    status = json.loads(out)
    assert status["is_valid"] is True
    assert "eyJ.secret-token" not in out


def test_get_prints_only_the_token(capsys):
    save_token("eyJ.secret-token", "1000000001")
    assert cli.main(["get"]) == 0
    assert capsys.readouterr().out == "eyJ.secret-token\n"


def test_get_without_token_fails(capsys):
    assert cli.main(["get"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "no valid token" in captured.err


def test_renew_reports_failure_without_totp_config(capsys, monkeypatch):
    monkeypatch.setattr(Config, "DHANHQ_TOTP_SECRET", None)
    assert cli.main(["renew"]) == 1
    assert "renewal failed" in capsys.readouterr().err


def test_totp_subcommand_does_not_exist():
    with pytest.raises(SystemExit) as exc:
        cli.main(["totp"])
    assert exc.value.code == 2


def test_status_uses_sqlite_under_data_by_default(tmp_path):
    """Fresh directory, no DATABASE_URL: the CLI creates ./data/dhan_gateway.db."""
    prefixes = ("DHANHQ_", "GATEWAY_", "FLASK_", "DATABASE_", "REDIS_", "NOTIFY_", "AUTO_RENEWAL_", "CORS_")
    env = {k: v for k, v in os.environ.items() if not k.startswith(prefixes)}
    env["DHANHQ_CLIENT_ID"] = "1000000001"
    proc = subprocess.run(
        [sys.executable, "-m", "dhan_gateway.cli", "status"],
        env=env, cwd=tmp_path, capture_output=True, text=True, timeout=60,
    )
    assert proc.returncode == 1, proc.stderr
    assert json.loads(proc.stdout)["has_token"] is False
    assert (tmp_path / "data" / "dhan_gateway.db").is_file()


def test_renew_then_get(capsys):
    """Cold start: renew stores the token (never printing it), get returns it."""
    from unittest.mock import MagicMock, patch

    response = MagicMock(status_code=200)
    response.json.return_value = {
        "accessToken": "eyJ.generated",
        "expiryTime": (datetime.now(timezone.utc) + timedelta(hours=24)).isoformat(),
    }
    with patch("dhan_gateway.token_manager.requests.post", return_value=response) as mock_post:
        assert cli.main(["renew"]) == 0
    assert mock_post.call_args[0][0] == "https://auth.dhan.co/app/generateAccessToken"
    renew_output = capsys.readouterr()
    assert "eyJ.generated" not in renew_output.out + renew_output.err

    assert cli.main(["get"]) == 0
    assert capsys.readouterr().out == "eyJ.generated\n"
