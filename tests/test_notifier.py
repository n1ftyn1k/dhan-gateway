"""Notifier implementations with mocked transports."""
from unittest.mock import MagicMock, patch

import pytest
import requests

from dhan_gateway import notifier
from dhan_gateway.config import Config


@pytest.fixture
def ok_response():
    response = MagicMock()
    response.ok = True
    return response


class TestSMTP:
    @patch("dhan_gateway.notifier.smtplib.SMTP")
    def test_sends_email(self, mock_smtp, monkeypatch):
        monkeypatch.setattr(Config, "SMTP_HOST", "smtp.example.com")
        monkeypatch.setattr(Config, "SMTP_PORT", 587)
        monkeypatch.setattr(Config, "SMTP_USERNAME", "user")
        monkeypatch.setattr(Config, "SMTP_PASSWORD", "pass")
        monkeypatch.setattr(Config, "SMTP_FROM", "gateway@example.com")
        monkeypatch.setattr(Config, "SMTP_TO", "me@example.com")

        assert notifier.SMTPNotifier().send("Subject line", "Body text") is True

        mock_smtp.assert_called_once_with("smtp.example.com", 587, timeout=15)
        smtp = mock_smtp.return_value.__enter__.return_value
        smtp.starttls.assert_called_once()
        smtp.login.assert_called_once_with("user", "pass")
        message = smtp.send_message.call_args[0][0]
        assert message["Subject"] == "Subject line"
        assert message["To"] == "me@example.com"
        assert "Body text" in message.get_content()


class TestWebhook:
    @patch("dhan_gateway.notifier.requests.post")
    def test_posts_json(self, mock_post, monkeypatch, ok_response):
        monkeypatch.setattr(Config, "NOTIFY_WEBHOOK_URL", "https://hooks.example.com/abc")
        mock_post.return_value = ok_response

        assert notifier.WebhookNotifier().send("S", "B") is True

        (url,), kwargs = mock_post.call_args
        assert url == "https://hooks.example.com/abc"
        assert kwargs["json"]["subject"] == "S"
        assert kwargs["json"]["body"] == "B"
        assert kwargs["json"]["text"] == "S\n\nB"

    @patch("dhan_gateway.notifier.requests.post")
    def test_http_error_is_failure(self, mock_post, monkeypatch):
        monkeypatch.setattr(Config, "NOTIFY_WEBHOOK_URL", "https://hooks.example.com/abc")
        mock_post.return_value.ok = False
        assert notifier.WebhookNotifier().send("S", "B") is False


class TestTelegram:
    @patch("dhan_gateway.notifier.requests.post")
    def test_calls_send_message(self, mock_post, monkeypatch, ok_response):
        monkeypatch.setattr(Config, "TELEGRAM_BOT_TOKEN", "000:TESTTOKEN")
        monkeypatch.setattr(Config, "TELEGRAM_CHAT_ID", "42")
        mock_post.return_value = ok_response

        assert notifier.TelegramNotifier().send("S", "B") is True

        (url,), kwargs = mock_post.call_args
        assert url == "https://api.telegram.org/bot000:TESTTOKEN/sendMessage"
        assert kwargs["json"] == {"chat_id": "42", "text": "S\n\nB"}


class TestDispatch:
    def test_no_channels_means_nothing_sent(self, monkeypatch):
        monkeypatch.setattr(Config, "NOTIFY_CHANNELS", [])
        assert notifier.notify("S", "B") is False

    @patch("dhan_gateway.notifier.requests.post")
    def test_dispatches_to_all_channels_and_survives_failures(self, mock_post, monkeypatch, ok_response, caplog):
        monkeypatch.setattr(Config, "NOTIFY_CHANNELS", ["telegram", "webhook", "pigeon"])
        monkeypatch.setattr(Config, "TELEGRAM_BOT_TOKEN", "000:TESTTOKEN")
        monkeypatch.setattr(Config, "TELEGRAM_CHAT_ID", "42")
        monkeypatch.setattr(Config, "NOTIFY_WEBHOOK_URL", "https://hooks.example.com/abc")
        mock_post.side_effect = [
            requests.exceptions.ConnectionError("https://api.telegram.org/bot000:TESTTOKEN/sendMessage unreachable"),
            ok_response,
        ]

        assert notifier.notify("S", "B") is True
        assert mock_post.call_count == 2
        # Credentials embedded in URLs must not reach the logs
        assert "TESTTOKEN" not in caplog.text

    @patch("dhan_gateway.notifier.notify")
    def test_renewal_failure_message(self, mock_notify):
        notifier.send_renewal_failure("Invalid PIN", 1)
        subject, body = mock_notify.call_args[0]
        assert "failed" in subject
        assert "Invalid PIN" in body and "/auth/manual" in body

    @patch("dhan_gateway.notifier.notify")
    def test_expiring_and_expired_reminders(self, mock_notify, active_token_status, no_token_status):
        notifier.send_token_refresh_reminder(active_token_status)
        assert "expires soon" in mock_notify.call_args[0][0]
        notifier.send_token_refresh_reminder(no_token_status)
        assert "expired" in mock_notify.call_args[0][0]
