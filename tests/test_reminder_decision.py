"""Unit tests for daily reminder decision logic."""
from datetime import datetime, timedelta, timezone


class TestShouldSendDailyReminder:
    def test_skip_when_renewal_succeeded_today(self):
        from dhan_gateway.notifier import should_send_daily_reminder
        now_ist_iso = datetime.now(timezone.utc).isoformat()
        status = {
            "has_token": True,
            "is_valid": True,
            "last_renewed_at": now_ist_iso,
            "last_renewal_result": "success",
        }
        send, reason = should_send_daily_reminder(status)
        assert send is False
        assert "already" in reason.lower() or "success" in reason.lower()

    def test_skip_when_renewal_failed_today(self):
        from dhan_gateway.notifier import should_send_daily_reminder
        now_iso = datetime.now(timezone.utc).isoformat()
        status = {
            "has_token": True,
            "is_valid": True,
            "last_renewed_at": now_iso,
            "last_renewal_result": "failed",
        }
        send, reason = should_send_daily_reminder(status)
        assert send is False
        assert "failed" in reason.lower()

    def test_send_when_no_token(self):
        from dhan_gateway.notifier import should_send_daily_reminder
        status = {
            "has_token": False,
            "is_valid": False,
            "last_renewed_at": None,
            "last_renewal_result": None,
        }
        send, reason = should_send_daily_reminder(status)
        assert send is True

    def test_send_when_token_expired(self):
        from dhan_gateway.notifier import should_send_daily_reminder
        status = {
            "has_token": True,
            "is_valid": False,
            "last_renewed_at": None,
            "last_renewal_result": None,
        }
        send, reason = should_send_daily_reminder(status)
        assert send is True

    def test_send_when_last_renewed_was_yesterday(self):
        from dhan_gateway.notifier import should_send_daily_reminder
        yesterday = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
        status = {
            "has_token": True,
            "is_valid": False,
            "last_renewed_at": yesterday,
            "last_renewal_result": "success",
        }
        send, reason = should_send_daily_reminder(status)
        assert send is True
