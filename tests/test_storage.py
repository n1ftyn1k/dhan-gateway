"""Token store on SQLite (the default backend)."""
from datetime import datetime, timedelta, timezone

import pytest

from dhan_gateway import database
from dhan_gateway.database import (
    DhanHQToken,
    get_active_token,
    get_token_status,
    init_database,
    log_api_request,
    save_token,
    update_token_renewal,
)


@pytest.fixture(autouse=True)
def empty_store():
    assert init_database()
    db = database.get_db_session()
    db.query(DhanHQToken).delete()
    db.commit()
    db.close()


def test_engine_is_sqlite():
    assert database.engine.dialect.name == "sqlite"


def test_save_and_read_back_token_with_aware_datetimes():
    expires = datetime.now(timezone.utc) + timedelta(hours=24)
    save_token("eyJ.first", "1000000001", expires_at=expires)

    token = get_active_token()
    assert token.access_token == "eyJ.first"
    assert token.expires_at.tzinfo is not None
    assert abs((token.expires_at - expires).total_seconds()) < 1

    status = get_token_status()
    assert status["has_token"] and status["is_valid"]
    assert 1430 <= status["minutes_until_expiry"] <= 1440


def test_only_latest_token_is_active():
    save_token("eyJ.first", "1000000001")
    save_token("eyJ.second", "1000000001")
    assert get_active_token().access_token == "eyJ.second"


def test_expired_token_is_not_returned():
    save_token("eyJ.old", "1000000001", expires_at=datetime.now(timezone.utc) - timedelta(minutes=1))
    assert get_active_token() is None
    assert get_token_status()["has_token"] is False


def test_renewal_on_empty_store_creates_token():
    """Cold start: the first TOTP-generated token has no row to update."""
    assert update_token_renewal("eyJ.fresh", datetime.now(timezone.utc) + timedelta(hours=24))
    status = get_token_status()
    assert status["is_valid"]
    assert status["auth_method"] == "auto_renewed"
    assert status["renewal_count"] == 1
    assert status["last_renewal_result"] == "success"


def test_request_log_accepts_json_params():
    assert log_api_request("/option-chain/NIFTY", request_params={"symbol": "NIFTY"}, response_status=200)
    assert database.get_database_stats()["api_logs"]["total"] >= 1
