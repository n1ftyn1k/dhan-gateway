"""
Background scheduler for dhan-gateway.

Runs in-process (APScheduler), so the server MUST run as a single process:
with N gunicorn workers there would be N schedulers and every cron job
(including the daily token renewal, which Dhan rate-limits) would fire N times.
"""

import logging
from datetime import datetime, timedelta, timezone

from apscheduler.schedulers.background import BackgroundScheduler

from dhan_gateway.config import get_config
from dhan_gateway.instruments import instrument_master
from dhan_gateway.notifier import (
    send_renewal_failure,
    send_renewal_success,
    send_token_refresh_reminder,
    should_send_daily_reminder,
)
from dhan_gateway.token_manager import token_manager

logger = logging.getLogger(__name__)
config = get_config()

_scheduler = None


def send_daily_reminder_job():
    """Daily reminder; only sends if the renewal job didn't already notify today."""
    try:
        status = token_manager.get_status()
        should_send, reason = should_send_daily_reminder(status)

        if not should_send:
            logger.info(f"Skipping daily reminder: {reason}")
            return

        logger.info(f"Sending daily reminder: {reason}")
        if not send_token_refresh_reminder(status):
            logger.error("Failed to send daily reminder")

    except Exception as e:
        logger.error(f"Daily reminder job failed ({type(e).__name__})")


def _schedule_late_retry():
    """Queue one more renewal run after a run exhausted its attempts."""
    minutes = config.AUTO_RENEWAL_LATE_RETRY_MINUTES
    if _scheduler is None or minutes <= 0:
        return
    _scheduler.add_job(
        func=daily_token_renewal_job,
        kwargs={'allow_late_retry': False},
        trigger="date",
        run_date=datetime.now(timezone.utc) + timedelta(minutes=minutes),
        id='renewal_late_retry_job',
        name='Late retry of token renewal',
        replace_existing=True,
    )
    logger.info(f"Scheduled one more renewal attempt in {minutes} minutes")


def daily_token_renewal_job(allow_late_retry: bool = True):
    """Generate a fresh token via TOTP + PIN, with retries, and notify the outcome.

    If every attempt fails for a transient reason, one later run is scheduled
    (AUTO_RENEWAL_LATE_RETRY_MINUTES). Terminal failures such as a wrong PIN
    are never retried automatically.
    """
    try:
        logger.info("Starting scheduled token renewal")
        result = token_manager.renew_token_with_retry(
            max_attempts=config.AUTO_RENEWAL_MAX_ATTEMPTS,
            backoff_seconds=config.AUTO_RENEWAL_BACKOFF_SECONDS,
        )

        if result.get("success"):
            logger.info(f"Scheduled renewal succeeded after {result.get('attempts')} attempt(s)")
            send_renewal_success(token_manager.get_status())
        else:
            attempts = result.get('attempts', 0)
            err = result.get('error', 'unknown')
            logger.error(f"Scheduled renewal failed after {attempts} attempt(s): {err}")
            send_renewal_failure(error_detail=err, attempts=attempts)
            if allow_late_retry and not result.get("terminal"):
                _schedule_late_retry()

    except Exception as e:
        logger.error(f"Renewal job crashed ({type(e).__name__})")
        send_renewal_failure(error_detail=f"Internal error ({type(e).__name__})", attempts=0)


def start_scheduler() -> BackgroundScheduler:
    """Start the background scheduler and register the daily jobs."""
    global _scheduler
    scheduler = _scheduler = BackgroundScheduler(timezone=config.TIMEZONE)

    if config.AUTO_RENEWAL_ENABLED:
        hour, minute = map(int, config.AUTO_RENEWAL_TIME.split(':'))
        scheduler.add_job(
            func=daily_token_renewal_job,
            trigger="cron",
            hour=hour,
            minute=minute,
            id='daily_token_renewal_job',
            name='Daily DhanHQ token renewal',
            max_instances=1,
            coalesce=True,
        )
        logger.info(f"Scheduled daily token renewal at {hour:02d}:{minute:02d} {config.TIMEZONE}")

        # Startup catch-up: no valid token, or today's scheduled run was missed while
        # the service was down. Runs once, in the scheduler thread, so retries
        # (minutes of backoff) don't block the server from accepting requests.
        try:
            if token_manager.should_run_startup_catchup():
                logger.info("Startup catch-up renewal triggered")
                scheduler.add_job(
                    func=daily_token_renewal_job,
                    id='startup_catchup_renewal_job',
                    name='Startup catch-up token renewal',
                )
        except Exception as e:
            logger.error(f"Startup catch-up check failed ({type(e).__name__})")

    if config.NOTIFY_CHANNELS:
        hour, minute = map(int, config.NOTIFY_REMINDER_TIME.split(':'))
        scheduler.add_job(
            func=send_daily_reminder_job,
            trigger="cron",
            hour=hour,
            minute=minute,
            id='daily_reminder_job',
            name='Daily token reminder'
        )
        logger.info(f"Scheduled daily token reminder at {hour:02d}:{minute:02d} {config.TIMEZONE}")

    # Load the instrument list in the scheduler thread, so neither startup nor the
    # first request waits for the download. Later days refresh on first use.
    scheduler.add_job(func=instrument_master.ensure_current, id='instruments_warmup_job',
                      name='Load the instrument list')

    scheduler.start()
    logger.info(f"Background scheduler started (auto-renewal: "
                f"{'ENABLED' if config.AUTO_RENEWAL_ENABLED else 'DISABLED'}, "
                f"notifications: {', '.join(config.NOTIFY_CHANNELS) or 'none'})")
    return scheduler
