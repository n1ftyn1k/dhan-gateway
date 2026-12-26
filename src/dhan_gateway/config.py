"""
Configuration module for dhan-gateway.

All settings come from environment variables (a `.env` file in the working
directory is loaded if present). Importing this module never raises; the
server validates what it needs at startup via `Config.validate_server_config()`.
"""

import logging
import math
import os
import re
import secrets
import tempfile
from datetime import date
from zoneinfo import ZoneInfo

from dotenv import find_dotenv, load_dotenv

import dhan_gateway

# usecwd: look for .env where the process is started, not next to the installed package
load_dotenv(find_dotenv(usecwd=True))

DEMO_API_KEY = 'demo-key-for-made-up-prices-only'

# What a demo reads in place of the environment and .env, which can belong to a real gateway.
# None: unset, so the default applies. DATABASE_URL gets a temporary file.
DEMO_ENVIRONMENT = {
    'GATEWAY_API_KEY': DEMO_API_KEY,
    'FLASK_SECRET_KEY': None,
    'SESSION_COOKIE_SECURE': 'false',
    'CORS_ORIGINS': None,
    'DATABASE_URL': None,
    'REDIS_URL': None,
    'DHANHQ_CLIENT_ID': 'DEMO',
    'DHANHQ_BASE_URL': 'https://demo.invalid',
    'DHANHQ_TOTP_SECRET': None,
    'DHANHQ_PIN': None,
    'DHANHQ_API_KEY': None,
    'DHANHQ_API_SECRET': None,
    'INSTRUMENTS_URL': None,
    'INSTRUMENTS_REFRESH': 'false',
    'MARKET_EXTRA_HOLIDAYS': None,
    'MARKET_EXTRA_SESSIONS': None,
    'AUTO_RENEWAL_ENABLED': 'false',
    'AUTO_RENEWAL_TIME': None,
    'AUTO_RENEWAL_MAX_ATTEMPTS': None,
    'AUTO_RENEWAL_BACKOFF_SECONDS': None,
    'AUTO_RENEWAL_LATE_RETRY_MINUTES': None,
    'NOTIFY_CHANNELS': None,
    'NOTIFY_REMINDER_TIME': None,
    'NOTIFY_WEBHOOK_URL': None,
    'SMTP_HOST': None,
    'SMTP_PORT': None,
    'SMTP_USERNAME': None,
    'SMTP_PASSWORD': None,
    'SMTP_STARTTLS': None,
    'SMTP_FROM': None,
    'SMTP_TO': None,
    'TELEGRAM_BOT_TOKEN': None,
    'TELEGRAM_CHAT_ID': None,
}

if dhan_gateway.DEMO:
    for _name, _value in DEMO_ENVIRONMENT.items():
        os.environ.pop(_name, None)
        if _value is not None:
            os.environ[_name] = _value
    # Removed when the process ends
    _demo_directory = tempfile.TemporaryDirectory(prefix='dhan-gateway-demo-')
    os.environ['DATABASE_URL'] = f'sqlite:///{_demo_directory.name}/demo.db'
    os.environ['FLASK_SECRET_KEY'] = secrets.token_hex(32)

# Shipped in the pre-open-source code; refuse to sign sessions with it.
INSECURE_SECRET_KEYS = {'dhanhq-api-service-secret-key', 'change-me'}
MIN_API_KEY_LENGTH = 32
_HH_MM = re.compile(r'^([01]\d|2[0-3]):[0-5]\d$')


class ConfigError(Exception):
    """Raised when required configuration is missing or unsafe."""


def _bool(name: str, default: str = 'false') -> bool:
    return os.getenv(name, default).strip().lower() in ('true', '1', 'yes')


def _csv(name: str) -> list:
    return [item.strip() for item in os.getenv(name, '').split(',') if item.strip()]


def parse_backoff(value: str) -> list:
    """Parse "150,180" into [150, 180]; [] if malformed (reported by validate_server_config)."""
    try:
        seconds = [int(item) for item in value.split(',')]
    except ValueError:
        return []
    return seconds if all(s > 0 for s in seconds) else []


# Settings that could not be parsed; reported by validate_server_config
_invalid_settings = []


def _number(name: str, default, cast=int, fallback_name: str = None):
    """Read a non-negative number; on a bad value keep the default and record the problem."""
    for source in filter(None, (name, fallback_name)):
        raw = os.getenv(source)
        if raw:
            break
    else:
        return default
    try:
        value = cast(raw)
        if value < 0 or not math.isfinite(value):
            raise ValueError
        return value
    except ValueError:
        kind = 'a whole number' if cast is int else 'a number'
        _invalid_settings.append(f"{source} must be {kind} >= 0, got {raw!r}.")
        return default


_SESSION = re.compile(r'^(\d{4}-\d{2}-\d{2}) (\d{2}:\d{2})-(\d{2}:\d{2})(?:/(\d{2}:\d{2}))?$')


def _date(value: str) -> date:
    """Parse YYYY-MM-DD only; date.fromisoformat also takes 20270520 and week dates."""
    if not re.match(r'^\d{4}-\d{2}-\d{2}$', value):
        raise ValueError
    return date.fromisoformat(value)


def _dates(name: str) -> set:
    """Read "2027-05-20,2027-06-01"; record the problem and return nothing on a bad value."""
    try:
        return {_date(item) for item in _csv(name)}
    except ValueError:
        _invalid_settings.append(f"{name} must be comma-separated YYYY-MM-DD dates, got {os.getenv(name)!r}.")
        return set()


def _sessions(name: str) -> dict:
    """Read "2027-10-29 18:00-19:15/19:25,..." into {date: (open, equity close, derivatives close)}.

    The derivatives close is optional (default: the equity close). A bad value is handled as in _dates.
    """
    sessions = {}
    try:
        for item in _csv(name):
            match = _SESSION.match(item)
            if not match:
                raise ValueError
            day, hours = _date(match[1]), (match[2], match[3], match[4] or match[3])
            if day in sessions or not all(map(_HH_MM.match, hours)) or hours[0] >= min(hours[1:]):
                raise ValueError
            sessions[day] = hours
        return sessions
    except ValueError:
        _invalid_settings.append(
            f"{name} must be comma-separated YYYY-MM-DD HH:MM-HH:MM[/HH:MM] sessions, one per date, "
            f"got {os.getenv(name)!r}.")
        return {}


class Config:
    """Gateway configuration."""

    DEMO = dhan_gateway.DEMO

    # Service
    SERVICE_HOST = os.getenv('SERVICE_HOST', '127.0.0.1')
    SERVICE_PORT = int(os.getenv('SERVICE_PORT', 5003))
    SERVICE_NAME = os.getenv('SERVICE_NAME', 'dhan-gateway')
    SERVICE_PUBLIC_URL = os.getenv('SERVICE_PUBLIC_URL') or f'http://localhost:{SERVICE_PORT}'
    LOG_LEVEL = os.getenv('LOG_LEVEL', 'INFO')
    TIMEZONE = os.getenv('TIMEZONE', 'Asia/Kolkata')

    # Security
    GATEWAY_API_KEY = os.getenv('GATEWAY_API_KEY')
    SECRET_KEY = os.getenv('FLASK_SECRET_KEY')
    SESSION_COOKIE_SECURE = _bool('SESSION_COOKIE_SECURE', str(SERVICE_PUBLIC_URL.startswith('https://')))
    CORS_ORIGINS = _csv('CORS_ORIGINS')

    # Storage
    DATABASE_URL = os.getenv('DATABASE_URL') or 'sqlite:///./data/dhan_gateway.db'
    REDIS_URL = os.getenv('REDIS_URL')

    # DhanHQ API
    DHANHQ_CLIENT_ID = os.getenv('DHANHQ_CLIENT_ID')
    DHANHQ_BASE_URL = os.getenv('DHANHQ_BASE_URL', 'https://api.dhan.co/v2')

    # TOTP secret (Base32) + PIN: used to generate a fresh token without a browser
    DHANHQ_TOTP_SECRET = os.getenv('DHANHQ_TOTP_SECRET')
    DHANHQ_PIN = os.getenv('DHANHQ_PIN')

    # API key & secret consent flow (optional, powers the browser page at /auth/manual)
    DHANHQ_API_KEY = os.getenv('DHANHQ_API_KEY')
    DHANHQ_API_SECRET = os.getenv('DHANHQ_API_SECRET')

    # Cache TTLs (seconds)
    CACHE_OPTION_CHAIN_TTL = int(os.getenv('CACHE_OPTION_CHAIN_TTL', 60))
    CACHE_OHLC_TTL = int(os.getenv('CACHE_OHLC_TTL', 86400))
    CACHE_EXPIRY_TTL = int(os.getenv('CACHE_EXPIRY_TTL', 3600))
    CACHE_UNDERLYING_PRICE_TTL = int(os.getenv('CACHE_UNDERLYING_PRICE_TTL', 10))

    # Instrument master (Dhan's detailed scrip master CSV; public, no token needed)
    INSTRUMENTS_URL = os.getenv('INSTRUMENTS_URL') or 'https://images.dhan.co/api-data/api-scrip-master-detailed.csv'
    INSTRUMENTS_REFRESH = _bool('INSTRUMENTS_REFRESH', 'true')

    # Market calendar changes announced after this release
    MARKET_EXTRA_HOLIDAYS = _dates('MARKET_EXTRA_HOLIDAYS')
    MARKET_EXTRA_SESSIONS = _sessions('MARKET_EXTRA_SESSIONS')  # hours in IST; replaces that day's hours

    # Upstream rate limits per Dhan API category (https://docs.dhanhq.co/api/v2/, "Rate Limits").
    # 0 turns a limit off. Dhan allows one option-chain request per 3 s, measured on arrival;
    # the default leaves 0.1 s of headroom for network jitter.
    RATE_LIMIT_OPTION_CHAIN_SECONDS = _number(
        'RATE_LIMIT_OPTION_CHAIN_SECONDS', 3.1, float, fallback_name='RATE_LIMIT_SECONDS'
    )
    # RATE_LIMIT_SECONDS is the deprecated v0.1 name of the option-chain interval
    RATE_LIMIT_SECONDS_IN_USE = bool(
        os.getenv('RATE_LIMIT_SECONDS') and not os.getenv('RATE_LIMIT_OPTION_CHAIN_SECONDS')
    )
    RATE_LIMIT_OPTION_CHAIN_SCRIPS = _number('RATE_LIMIT_OPTION_CHAIN_SCRIPS', 10)
    RATE_LIMIT_OPTION_CHAIN_SCRIPS_WINDOW = _number('RATE_LIMIT_OPTION_CHAIN_SCRIPS_WINDOW', 8.0, float)
    RATE_LIMIT_DATA_PER_SECOND = _number('RATE_LIMIT_DATA_PER_SECOND', 5)
    RATE_LIMIT_DATA_PER_DAY = _number('RATE_LIMIT_DATA_PER_DAY', 100000)
    RATE_LIMIT_QUOTE_PER_SECOND = _number('RATE_LIMIT_QUOTE_PER_SECOND', 1)
    RATE_LIMIT_OTHER_PER_SECOND = _number('RATE_LIMIT_OTHER_PER_SECOND', 20)

    # Token Management
    TOKEN_REFRESH_BUFFER_MINUTES = 30

    # Auto-renewal (Dhan generateAccessToken API with TOTP + PIN)
    # On by default once the TOTP secret and PIN are both configured
    AUTO_RENEWAL_ENABLED = _bool('AUTO_RENEWAL_ENABLED', str(bool(DHANHQ_TOTP_SECRET and DHANHQ_PIN)))
    AUTO_RENEWAL_TIME = os.getenv('AUTO_RENEWAL_TIME', '07:15')  # HH:MM in TIMEZONE
    AUTO_RENEWAL_MAX_ATTEMPTS = int(os.getenv('AUTO_RENEWAL_MAX_ATTEMPTS', 3))
    AUTO_RENEWAL_BACKOFF_SECONDS = parse_backoff(os.getenv('AUTO_RENEWAL_BACKOFF_SECONDS', '150,180'))
    # One more renewal run this long after a run exhausts its attempts (0 = off)
    AUTO_RENEWAL_LATE_RETRY_MINUTES = int(os.getenv('AUTO_RENEWAL_LATE_RETRY_MINUTES', 30))

    # Notifications
    NOTIFY_CHANNELS = [c.lower() for c in _csv('NOTIFY_CHANNELS')]  # smtp, webhook, telegram
    NOTIFY_REMINDER_TIME = os.getenv('NOTIFY_REMINDER_TIME', '07:30')  # HH:MM in TIMEZONE
    SMTP_HOST = os.getenv('SMTP_HOST')
    SMTP_PORT = int(os.getenv('SMTP_PORT', 587))
    SMTP_USERNAME = os.getenv('SMTP_USERNAME')
    SMTP_PASSWORD = os.getenv('SMTP_PASSWORD')
    SMTP_STARTTLS = _bool('SMTP_STARTTLS', 'true')
    SMTP_FROM = os.getenv('SMTP_FROM')
    SMTP_TO = os.getenv('SMTP_TO')
    NOTIFY_WEBHOOK_URL = os.getenv('NOTIFY_WEBHOOK_URL')
    TELEGRAM_BOT_TOKEN = os.getenv('TELEGRAM_BOT_TOKEN')
    TELEGRAM_CHAT_ID = os.getenv('TELEGRAM_CHAT_ID')

    @classmethod
    def validate_server_config(cls):
        """Refuse to start the HTTP server with missing or unsafe settings."""
        problems = list(_invalid_settings)
        if not cls.DHANHQ_CLIENT_ID:
            problems.append("DHANHQ_CLIENT_ID is required (your Dhan client ID).")
        if not cls.GATEWAY_API_KEY:
            problems.append(
                "GATEWAY_API_KEY is required: every API route is protected by it. "
                "Generate one with: python -c \"import secrets; print(secrets.token_urlsafe(32))\""
            )
        elif len(cls.GATEWAY_API_KEY) < MIN_API_KEY_LENGTH:
            problems.append(
                f"GATEWAY_API_KEY must be at least {MIN_API_KEY_LENGTH} characters. "
                "Generate one with: python -c \"import secrets; print(secrets.token_urlsafe(32))\""
            )
        elif cls.GATEWAY_API_KEY == DEMO_API_KEY and not cls.DEMO:
            problems.append("GATEWAY_API_KEY is the public demo key. Generate your own with: "
                            "python -c \"import secrets; print(secrets.token_urlsafe(32))\"")
        if not cls.SECRET_KEY or cls.SECRET_KEY in INSECURE_SECRET_KEYS:
            problems.append(
                "FLASK_SECRET_KEY is required and must not be a known default: it signs the "
                "browser session cookie. Generate one with: python -c \"import secrets; print(secrets.token_hex(32))\""
            )
        for name in ('AUTO_RENEWAL_TIME', 'NOTIFY_REMINDER_TIME'):
            if not _HH_MM.match(getattr(cls, name) or ''):
                problems.append(f"{name} must be HH:MM in 24-hour time (e.g. 07:15), got {getattr(cls, name)!r}.")
        if not cls.AUTO_RENEWAL_BACKOFF_SECONDS:
            problems.append(
                "AUTO_RENEWAL_BACKOFF_SECONDS must be comma-separated positive integers (e.g. 150,180)."
            )
        try:
            ZoneInfo(cls.TIMEZONE)
        except Exception:
            problems.append(f"TIMEZONE must be an IANA timezone name (e.g. Asia/Kolkata), got {cls.TIMEZONE!r}.")
        if problems:
            raise ConfigError("Refusing to start:\n  - " + "\n  - ".join(problems))

    @classmethod
    def has_oauth_config(cls):
        """Check if the API key & secret consent flow is configured."""
        return bool(cls.DHANHQ_API_KEY and cls.DHANHQ_API_SECRET)

    @classmethod
    def has_totp_secret(cls):
        """Check if TOTP secret is configured for automated token generation."""
        return bool(cls.DHANHQ_TOTP_SECRET)


def get_config():
    """Get the configuration class."""
    return Config


def setup_logging():
    """Configure logging without ever letting HTTP client libraries log request lines.

    LOG_LEVEL applies to the `dhan_gateway` loggers only. urllib3 logs every
    request line at DEBUG, and those URLs carry the PIN, TOTP code and
    Telegram bot token, so its loggers are pinned at WARNING.
    """
    logging.basicConfig(
        level=logging.INFO,
        format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
        datefmt='%Y-%m-%d %H:%M:%S',
    )
    logging.getLogger('dhan_gateway').setLevel(getattr(logging, Config.LOG_LEVEL.upper(), logging.INFO))
    for name in ('urllib3', 'requests'):
        logging.getLogger(name).setLevel(logging.WARNING)
    if Config.RATE_LIMIT_SECONDS_IN_USE:
        logging.getLogger(__name__).warning(
            "RATE_LIMIT_SECONDS is deprecated: it now sets only the option-chain interval. "
            "Use RATE_LIMIT_OPTION_CHAIN_SECONDS instead."
        )
