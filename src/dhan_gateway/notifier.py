"""
Notification module for dhan-gateway.

A tiny `Notifier` interface with SMTP, generic JSON webhook and Telegram bot
implementations. Channels are selected with NOTIFY_CHANNELS (comma-separated).

Transport errors are logged by exception type only: webhook URLs and the
Telegram API URL embed credentials and would leak through exception text.
"""

import logging
import smtplib
from datetime import datetime, timezone
from email.message import EmailMessage
from typing import Any, Dict, List
from zoneinfo import ZoneInfo

import requests

from dhan_gateway.config import get_config

logger = logging.getLogger(__name__)
config = get_config()


class Notifier:
    """Interface: deliver a plain-text message, return True on success."""

    name = "base"

    def send(self, subject: str, body: str) -> bool:
        raise NotImplementedError


class SMTPNotifier(Notifier):
    name = "smtp"

    def send(self, subject: str, body: str) -> bool:
        message = EmailMessage()
        message["Subject"] = subject
        message["From"] = config.SMTP_FROM
        message["To"] = config.SMTP_TO
        message.set_content(body)

        with smtplib.SMTP(config.SMTP_HOST, config.SMTP_PORT, timeout=15) as smtp:
            if config.SMTP_STARTTLS:
                smtp.starttls()
            if config.SMTP_USERNAME:
                smtp.login(config.SMTP_USERNAME, config.SMTP_PASSWORD or "")
            smtp.send_message(message)
        return True


class WebhookNotifier(Notifier):
    """POSTs `{"source", "subject", "body", "text"}` as JSON to NOTIFY_WEBHOOK_URL.

    `text` (subject + body) makes the payload directly usable by Slack-compatible
    incoming webhooks.
    """

    name = "webhook"

    def send(self, subject: str, body: str) -> bool:
        response = requests.post(
            config.NOTIFY_WEBHOOK_URL,
            json={"source": config.SERVICE_NAME, "subject": subject, "body": body, "text": f"{subject}\n\n{body}"},
            timeout=15,
        )
        return response.ok


class TelegramNotifier(Notifier):
    name = "telegram"

    def send(self, subject: str, body: str) -> bool:
        response = requests.post(
            f"https://api.telegram.org/bot{config.TELEGRAM_BOT_TOKEN}/sendMessage",
            json={"chat_id": config.TELEGRAM_CHAT_ID, "text": f"{subject}\n\n{body}"},
            timeout=15,
        )
        return response.ok


NOTIFIERS = {cls.name: cls for cls in (SMTPNotifier, WebhookNotifier, TelegramNotifier)}


def get_notifiers() -> List[Notifier]:
    """Instantiate the notifiers listed in NOTIFY_CHANNELS."""
    notifiers = []
    for channel in config.NOTIFY_CHANNELS:
        if channel in NOTIFIERS:
            notifiers.append(NOTIFIERS[channel]())
        else:
            logger.warning(f"Unknown notification channel '{channel}' (known: {', '.join(NOTIFIERS)})")
    return notifiers


def notify(subject: str, body: str) -> bool:
    """
    Send a message on every configured channel.

    Returns:
        bool: True if at least one channel delivered it
    """
    delivered = False
    for notifier in get_notifiers():
        try:
            ok = notifier.send(subject, body)
        except Exception as e:
            logger.error(f"Notification via {notifier.name} failed ({type(e).__name__})")
            ok = False
        if ok:
            logger.info(f"Notification sent via {notifier.name}: {subject}")
            delivered = True
        else:
            logger.error(f"Notification via {notifier.name} was not delivered")
    return delivered


def _manual_url() -> str:
    return f"{config.SERVICE_PUBLIC_URL}/auth/manual"


def send_token_refresh_reminder(token_status: Dict[str, Any]) -> bool:
    """Send a "token expiring / expired" reminder based on token_manager.get_status()."""
    if token_status.get('has_token') and token_status.get('is_valid'):
        hours_remaining = (token_status.get('minutes_until_expiry') or 0) / 60
        subject = "DhanHQ token expires soon"
        body = (
            f"Your DhanHQ access token expires at {token_status.get('expires_at', 'unknown')} "
            f"({hours_remaining:.1f} hours remaining).\n\n"
            f"Generate a new one: {_manual_url()}"
        )
    else:
        subject = "DhanHQ token expired - action required"
        body = (
            "Your DhanHQ access token has expired or is not available.\n\n"
            f"Generate a new one: {_manual_url()}"
        )
    return notify(subject, body)


def send_renewal_success(token_status: Dict[str, Any]) -> bool:
    """Send confirmation after a successful auto-renewal."""
    return notify(
        "DhanHQ token auto-renewed",
        "Your DhanHQ access token was renewed automatically.\n\n"
        f"New expiry: {token_status.get('expires_at', 'unknown')}\n"
        f"Renewal count: {token_status.get('renewal_count', 0)}\n\n"
        "No action required.",
    )


def send_renewal_failure(error_detail: str, attempts: int) -> bool:
    """Send an alert after auto-renewal failed all retries."""
    return notify(
        "DhanHQ token auto-renewal failed - action required",
        f"The scheduled DhanHQ token auto-renewal failed after {attempts} attempt(s).\n\n"
        f"Last error: {error_detail}\n\n"
        f"Generate a token manually: {_manual_url()}",
    )


def send_test_notification() -> bool:
    """Send a test message to verify channel configuration."""
    return notify(
        "dhan-gateway notification test",
        "If you received this, notifications are configured correctly.\n"
        f"Sent at: {datetime.now(timezone.utc).isoformat()}",
    )


def _parse_iso_utc(iso_str: str) -> datetime:
    """Parse an ISO8601 string into a UTC datetime."""
    if iso_str.endswith('Z'):
        iso_str = iso_str.replace('Z', '+00:00')
    dt = datetime.fromisoformat(iso_str)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def should_send_daily_reminder(token_status: Dict[str, Any]) -> tuple:
    """
    Decide whether the daily reminder (NOTIFY_REMINDER_TIME) should fire.

    Keeps it to one notification per day by skipping if the renewal job
    already sent a success or failure message earlier today.

    Args:
        token_status: Result of token_manager.get_status()

    Returns:
        (bool, str): (should_send, reason)
    """
    tz = ZoneInfo(config.TIMEZONE)
    today_local = datetime.now(tz).date()

    last_renewed_str = token_status.get('last_renewed_at')
    last_result = token_status.get('last_renewal_result')

    if last_renewed_str and last_result in ('success', 'failed'):
        last_renewed_local = _parse_iso_utc(last_renewed_str).astimezone(tz).date()
        if last_renewed_local == today_local:
            return False, f"Renewal already attempted today with result={last_result}; notification already sent"

    has_token = token_status.get('has_token', False)
    is_valid = token_status.get('is_valid', False)

    if not has_token:
        return True, "No active token (cold-start)"
    if not is_valid:
        return True, "Token expired"

    return False, "Token valid and no renewal attempted today"
