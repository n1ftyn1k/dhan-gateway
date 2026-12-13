"""
Configuration module for dhan-gateway.

All settings come from environment variables (a `.env` file in the working
directory is loaded if present). Importing this module never raises; the
server validates what it needs at startup via `Config.validate_server_config()`.
"""

import os

from dotenv import find_dotenv, load_dotenv

# usecwd: look for .env where the process is started, not next to the installed package
load_dotenv(find_dotenv(usecwd=True))

# Shipped in the pre-open-source code; refuse to sign sessions with it.
INSECURE_SECRET_KEYS = {'dhanhq-api-service-secret-key', 'change-me'}


class ConfigError(Exception):
    """Raised when required configuration is missing or unsafe."""


def _bool(name: str, default: str = 'false') -> bool:
    return os.getenv(name, default).strip().lower() in ('true', '1', 'yes')


def _csv(name: str) -> list:
    return [item.strip() for item in os.getenv(name, '').split(',') if item.strip()]


class Config:
    """Gateway configuration."""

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
    SESSION_COOKIE_SECURE = _bool('SESSION_COOKIE_SECURE')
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

    # Minimum gap between upstream DhanHQ calls
    RATE_LIMIT_SECONDS = float(os.getenv('RATE_LIMIT_SECONDS', 3.1))

    # Token Management
    TOKEN_REFRESH_BUFFER_MINUTES = 30

    # Auto-renewal (Dhan generateAccessToken API with TOTP + PIN)
    AUTO_RENEWAL_ENABLED = _bool('AUTO_RENEWAL_ENABLED')
    AUTO_RENEWAL_TIME = os.getenv('AUTO_RENEWAL_TIME', '07:15')  # HH:MM in TIMEZONE
    AUTO_RENEWAL_MAX_ATTEMPTS = int(os.getenv('AUTO_RENEWAL_MAX_ATTEMPTS', 3))
    AUTO_RENEWAL_BACKOFF_SECONDS = [
        int(x) for x in os.getenv('AUTO_RENEWAL_BACKOFF_SECONDS', '150,180').split(',')
    ]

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
        problems = []
        if not cls.DHANHQ_CLIENT_ID:
            problems.append("DHANHQ_CLIENT_ID is required (your Dhan client ID).")
        if not cls.GATEWAY_API_KEY:
            problems.append(
                "GATEWAY_API_KEY is required: every API route is protected by it. "
                "Generate one with: python -c \"import secrets; print(secrets.token_urlsafe(32))\""
            )
        if not cls.SECRET_KEY or cls.SECRET_KEY in INSECURE_SECRET_KEYS:
            problems.append(
                "FLASK_SECRET_KEY is required and must not be a known default: it signs the "
                "browser session cookie. Generate one with: python -c \"import secrets; print(secrets.token_hex(32))\""
            )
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
