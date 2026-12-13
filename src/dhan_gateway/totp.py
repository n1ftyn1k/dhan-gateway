"""TOTP generation for Dhan's generateAccessToken API.

The code is only ever handed to the token manager; it is never logged or
exposed over HTTP.
"""

import logging
from typing import Any, Dict

import pyotp

from dhan_gateway.config import get_config

logger = logging.getLogger(__name__)
config = get_config()


def generate_current_totp() -> Dict[str, Any]:
    """Generate the current TOTP code from DHANHQ_TOTP_SECRET.

    Returns:
        Dict with success flag and code, or error.
    """
    secret = (config.DHANHQ_TOTP_SECRET or "").replace(" ", "").strip()
    if not secret:
        return {"success": False, "error": "TOTP secret not configured"}

    try:
        return {"success": True, "code": pyotp.TOTP(secret).now()}
    except Exception as e:
        # Never include the exception text: it can echo the secret
        logger.error(f"TOTP generation failed ({type(e).__name__}); check DHANHQ_TOTP_SECRET is valid Base32")
        return {"success": False, "error": "Invalid TOTP secret"}
