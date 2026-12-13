"""Regression tests for renewal correctness (single-flight, retries, catch-up, expiry)."""
import base64
import json
import threading
import time
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest

from dhan_gateway import database, scheduler
from dhan_gateway import token_manager as tm
from dhan_gateway.config import Config


def _jwt(exp: datetime) -> str:
    claims = base64.urlsafe_b64encode(json.dumps({"exp": int(exp.timestamp())}).encode()).decode().rstrip("=")
    return f"eyJhbGciOiJIUzUxMiJ9.{claims}.sig"


@pytest.fixture
def empty_store():
    assert database.init_database()
    db = database.get_db_session()
    db.query(database.DhanHQToken).delete()
    db.commit()
    db.close()


class TestSingleFlightRenewal:
    def test_concurrent_cold_start_renewals_make_one_call_and_one_row(self, empty_store, monkeypatch):
        calls = []

        def slow_post(url, **kwargs):
            calls.append(url)
            time.sleep(0.2)
            response = MagicMock(status_code=200)
            response.json.return_value = {"accessToken": _jwt(datetime.now(timezone.utc) + timedelta(hours=24))}
            return response

        monkeypatch.setattr(tm.requests, "post", slow_post)
        monkeypatch.setattr(tm, "generate_current_totp", lambda: {"success": True, "code": "123456"})
        manager = tm.TokenManager()
        results = []
        threads = [threading.Thread(target=lambda: results.append(manager.renew_token())) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        assert len(calls) == 1
        assert [r["success"] for r in results] == [True] * 4
        db = database.get_db_session()
        try:
            assert db.query(database.DhanHQToken).filter(database.DhanHQToken.is_active.is_(True)).count() == 1
        finally:
            db.close()


class TestManualTokenExpiry:
    def test_manual_token_uses_jwt_exp(self, empty_store):
        exp = (datetime.now(timezone.utc) + timedelta(hours=3)).replace(microsecond=0)
        assert tm.TokenManager().save_manual_token(_jwt(exp)) is True
        assert database.get_active_token(touch=False).expires_at == exp

    def test_manual_token_without_exp_falls_back_to_expires_hours(self, empty_store):
        assert tm.TokenManager().save_manual_token("eyJ.opaque", expires_hours=2) is True
        remaining = database.get_active_token(touch=False).expires_at - datetime.now(timezone.utc)
        assert timedelta(minutes=119) < remaining <= timedelta(hours=2)


class TestValidateToken:
    @patch("dhan_gateway.token_manager.requests.get")
    def test_validates_against_profile(self, mock_get):
        mock_get.return_value = MagicMock(status_code=200)
        mock_get.return_value.json.return_value = {"dhanClientId": "1000000001"}
        is_valid, _ = tm.TokenManager().validate_token("eyJ.x")
        assert is_valid is True
        assert mock_get.call_args[0][0] == f"{Config.DHANHQ_BASE_URL}/profile"
        assert mock_get.call_args[1]["headers"]["access-token"] == "eyJ.x"


class TestRetryBackoff:
    @patch("dhan_gateway.token_manager.time.sleep")
    def test_more_attempts_than_backoff_entries(self, mock_sleep):
        manager = tm.TokenManager()
        with patch.object(tm.TokenManager, "renew_token",
                          return_value={"success": False, "terminal": False, "error": "timeout"}):
            result = manager.renew_token_with_retry(max_attempts=5, backoff_seconds=[150, 180])
        assert result["success"] is False
        assert result["attempts"] == 5
        assert [c.args[0] for c in mock_sleep.call_args_list] == [150, 180, 180, 180]


class TestRenewalJob:
    @pytest.fixture(autouse=True)
    def no_scheduler(self, monkeypatch):
        monkeypatch.setattr(scheduler, "_scheduler", None)

    def test_exhausted_attempts_notify_failure(self, monkeypatch):
        monkeypatch.setattr(Config, "AUTO_RENEWAL_MAX_ATTEMPTS", 5)
        monkeypatch.setattr(Config, "AUTO_RENEWAL_BACKOFF_SECONDS", [150, 180])
        monkeypatch.setattr(tm.time, "sleep", lambda _: None)
        with patch.object(tm.TokenManager, "renew_token",
                          return_value={"success": False, "terminal": False, "error": "timeout"}), \
                patch.object(scheduler, "send_renewal_failure") as failure:
            scheduler.daily_token_renewal_job()
        failure.assert_called_once_with(error_detail="timeout", attempts=5)

    def test_crash_still_notifies(self):
        with patch.object(scheduler.token_manager, "renew_token_with_retry", side_effect=RuntimeError("boom")), \
                patch.object(scheduler, "send_renewal_failure") as failure:
            scheduler.daily_token_renewal_job()
        failure.assert_called_once()
        assert "boom" not in str(failure.call_args)

    def _run_failed_job(self, monkeypatch, result, **kwargs):
        from apscheduler.schedulers.background import BackgroundScheduler
        sched = BackgroundScheduler(timezone=Config.TIMEZONE)
        monkeypatch.setattr(scheduler, "_scheduler", sched)
        monkeypatch.setattr(Config, "AUTO_RENEWAL_LATE_RETRY_MINUTES", 30)
        with patch.object(scheduler.token_manager, "renew_token_with_retry", return_value=result), \
                patch.object(scheduler, "send_renewal_failure"):
            scheduler.daily_token_renewal_job(**kwargs)
        return sched.get_jobs()

    def test_one_late_retry_is_scheduled_after_transient_failure(self, monkeypatch):
        jobs = self._run_failed_job(monkeypatch, {"success": False, "terminal": False, "error": "t", "attempts": 3})
        assert [job.id for job in jobs] == ["renewal_late_retry_job"]
        delay = jobs[0].trigger.run_date - datetime.now(timezone.utc)
        assert timedelta(minutes=29) < delay <= timedelta(minutes=30)

    def test_late_retry_does_not_chain(self, monkeypatch):
        result = {"success": False, "terminal": False, "error": "t", "attempts": 3}
        assert self._run_failed_job(monkeypatch, result, allow_late_retry=False) == []

    def test_terminal_failure_is_not_retried_later(self, monkeypatch):
        result = {"success": False, "terminal": True, "error": "Invalid PIN", "attempts": 1}
        assert self._run_failed_job(monkeypatch, result) == []


class TestCatchupAfterFailedRenewal:
    @patch("dhan_gateway.token_manager.get_token_status")
    def test_failed_renewal_today_does_not_count_as_renewed(self, mock_status, active_token_status, monkeypatch):
        monkeypatch.setattr(Config, "AUTO_RENEWAL_TIME", "00:00")
        mock_status.return_value = {**active_token_status, "last_renewal_result": "failed"}
        assert tm.TokenManager().should_run_startup_catchup() is True

    @patch("dhan_gateway.token_manager.get_token_status")
    def test_successful_renewal_today_still_skips(self, mock_status, active_token_status, monkeypatch):
        monkeypatch.setattr(Config, "AUTO_RENEWAL_TIME", "00:00")
        mock_status.return_value = active_token_status
        assert tm.TokenManager().should_run_startup_catchup() is False
