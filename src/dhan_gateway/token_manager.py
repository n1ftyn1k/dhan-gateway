"""
Token Manager module for dhan-gateway.

Handles token lifecycle management including validation, the API key & secret
consent flow, and automatic token generation via TOTP + PIN.

Never log tokens, the PIN, the TOTP secret or TOTP codes from this module.
Exceptions raised by `requests` carry the request URL, and the
generateAccessToken URL contains the PIN and TOTP code, so only exception
type names are logged.
"""

import base64
import json
import logging
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional, Tuple
from zoneinfo import ZoneInfo

import requests

from dhan_gateway.config import get_config
from dhan_gateway.database import (
    get_active_token,
    get_token_status,
    log_api_request,
    mark_renewal_failed,
    save_token,
    update_token_renewal,
)
from dhan_gateway.metrics import count_renewal, upstream_request
from dhan_gateway.ratelimit import bucket_for, limiters
from dhan_gateway.totp import generate_current_totp

# Setup logging
logger = logging.getLogger(__name__)

# Configuration
config = get_config()


GENERATE_TOKEN_URL = "https://auth.dhan.co/app/generateAccessToken"

# Renewals are single-flight: Dhan allows one generation per 2 minutes and each
# new token invalidates the previous one, so concurrent callers share one call.
_renew_lock = threading.Lock()
_last_renew_result: Dict[str, Any] = {}


def _token_expiry(access_token: str, expiry_time: Optional[str]) -> Optional[datetime]:
    """
    Work out when a freshly generated token expires.

    The JWT `exp` claim is authoritative. Dhan's `expiryTime` field carries no
    UTC offset and is in Indian time, so it is only used as a fallback.
    """
    try:
        payload = access_token.split('.')[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + '=' * (-len(payload) % 4)))
        return datetime.fromtimestamp(int(claims['exp']), tz=timezone.utc)
    except Exception:
        pass

    if not expiry_time:
        return None
    try:
        expires_at = datetime.fromisoformat(expiry_time.replace('Z', '+00:00'))
    except ValueError:
        return None
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=ZoneInfo('Asia/Kolkata'))
    return expires_at.astimezone(timezone.utc)


class TokenManager:
    """Manages DhanHQ authentication tokens."""

    def __init__(self):
        self.base_url = config.DHANHQ_BASE_URL
        self.client_id = config.DHANHQ_CLIENT_ID
        self.api_key = config.DHANHQ_API_KEY
        self.api_secret = config.DHANHQ_API_SECRET

    def get_valid_token(self) -> Optional[str]:
        """
        Get a valid access token, refreshing if necessary.

        Returns:
            str or None: Valid access token if available
        """
        try:
            # Check current token status
            status = get_token_status()

            if status["has_token"] and status["is_valid"] and not status["requires_refresh"]:
                # Token is valid and doesn't need refresh
                token = get_active_token()
                logger.debug("Using existing valid token")
                return token.access_token if token else None

            if status["requires_refresh"] or not status["is_valid"]:
                logger.info("Token requires refresh or is invalid")

                # Try to refresh token automatically
                if self.has_oauth_config():
                    logger.info("Attempting OAuth token refresh...")
                    new_token = self.refresh_token_oauth()
                    if new_token:
                        return new_token
                else:
                    logger.warning("No OAuth config available for automatic refresh")

                # If OAuth failed or not configured, check if we still have a usable token
                if status["has_token"] and status["is_valid"]:
                    token = get_active_token()
                    logger.warning("Using existing token despite refresh requirement")
                    return token.access_token if token else None

            logger.error("No valid token available")
            return None

        except Exception as e:
            logger.error(f"Error getting valid token ({type(e).__name__})")
            return None

    def save_manual_token(self, access_token: str, client_name: str = None,
                         expires_hours: int = 24) -> bool:
        """
        Save manually provided token.

        Args:
            access_token: DhanHQ JWT access token
            client_name: Optional client name
            expires_hours: Validity in hours, used only if the token has no readable `exp` claim

        Returns:
            bool: Success status
        """
        try:
            expires_at = _token_expiry(access_token, None) or (
                datetime.now(timezone.utc) + timedelta(hours=expires_hours)
            )

            save_token(
                access_token=access_token,
                client_id=self.client_id,
                client_name=client_name,
                expires_at=expires_at,
                auth_method='manual'
            )

            logger.info(f"Manual token saved successfully. Expires: {expires_at}")
            return True

        except Exception as e:
            logger.error(f"Failed to save manual token ({type(e).__name__})")
            return False

    def validate_token(self, access_token: str) -> Tuple[bool, Dict[str, Any]]:
        """
        Validate token by making a test API call.

        Args:
            access_token: Token to validate

        Returns:
            Tuple[bool, Dict]: (is_valid, response_data)
        """
        try:
            headers = {
                'access-token': access_token,
                'client-id': self.client_id,
                'Content-Type': 'application/json'
            }

            # Dhan documents the profile API as the token validity check
            url = f"{self.base_url}/profile"
            limiters[bucket_for("/profile")].acquire()
            start_time = time.time()

            with upstream_request("/profile") as call:
                response = requests.get(url, headers=headers, timeout=10)
                call.status = response.status_code
            response_time_ms = int((time.time() - start_time) * 1000)

            # Log the validation attempt
            log_api_request(
                endpoint="/profile",
                method="GET",
                response_status=response.status_code,
                response_time_ms=response_time_ms,
                dhanhq_api_call=True
            )

            if response.status_code == 200:
                logger.debug("Token validation successful")
                return True, response.json()
            elif response.status_code == 401:
                logger.warning("Token validation failed: Unauthorized")
                return False, {"error": "Invalid or expired token"}
            else:
                logger.warning(f"Token validation returned status {response.status_code}")
                return False, {"error": f"Validation failed with status {response.status_code}"}

        except requests.exceptions.Timeout:
            logger.error("Token validation timed out")
            return False, {"error": "Validation request timed out"}
        except Exception as e:
            logger.error(f"Token validation error ({type(e).__name__})")
            return False, {"error": "Validation request failed"}

    def renew_token(self) -> Dict[str, Any]:
        """
        Generate a fresh 24h access token via POST /app/generateAccessToken.

        Uses TOTP + PIN to authenticate automatically (no browser login required).
        The new token replaces the current active token in the DB (Dhan
        invalidates the prior token server-side when a new one is generated).

        Note: Dhan returns HTTP 200 even for some error conditions like
        "Invalid TOTP" and rate-limit. Check response body, not just status_code.

        Returns:
            Dict with keys:
                success (bool)
                access_token (str, on success)
                expires_at (str ISO8601, on success)
                error (str, on failure)
                status_code (int, on HTTP failure)
                terminal (bool): if True, retry would not help
                retry_after (int, seconds, when rate limited)
        """
        global _last_renew_result
        if not _renew_lock.acquire(blocking=False):
            # Another thread is renewing right now: wait for it and share its result
            with _renew_lock:
                return dict(_last_renew_result)
        try:
            _last_renew_result = self._renew_token()
            count_renewal(_last_renew_result)
            return dict(_last_renew_result)
        finally:
            _renew_lock.release()

    def _renew_token(self) -> Dict[str, Any]:
        if not config.DHANHQ_TOTP_SECRET or not config.DHANHQ_PIN:
            return {
                "success": False,
                "terminal": True,
                "error": "DHANHQ_TOTP_SECRET or DHANHQ_PIN not configured",
            }

        totp_result = generate_current_totp()
        if not totp_result.get("success"):
            return {
                "success": False,
                "terminal": True,
                "error": f"TOTP generation failed: {totp_result.get('error')}",
            }
        totp_code = totp_result["code"]

        url = GENERATE_TOKEN_URL
        params = {
            "dhanClientId": self.client_id,
            "pin": str(config.DHANHQ_PIN),
            "totp": str(totp_code),
        }

        try:
            start = time.time()
            with upstream_request("/app/generateAccessToken") as call:
                response = requests.post(url, params=params, timeout=15)
                call.status = response.status_code
            elapsed_ms = int((time.time() - start) * 1000)

            log_api_request(
                endpoint="/app/generateAccessToken",
                method="POST",
                response_status=response.status_code,
                response_time_ms=elapsed_ms,
                dhanhq_api_call=True,
            )

            try:
                data = response.json()
            except ValueError:
                return {
                    "success": False,
                    "terminal": False,
                    "error": f"HTTP {response.status_code}: non-JSON response",
                    "status_code": response.status_code,
                }

            if response.status_code == 200 and data.get("accessToken"):
                new_token = data["accessToken"]
                new_expires_at = _token_expiry(new_token, data.get("expiryTime"))
                if new_expires_at is None:
                    mark_renewal_failed()
                    return {
                        "success": False,
                        "terminal": True,
                        "error": "Could not determine token expiry from response",
                        "status_code": 200,
                    }

                ok = update_token_renewal(new_token, new_expires_at, result='success')
                if not ok:
                    logger.error("DB update failed after successful generateAccessToken")
                    return {
                        "success": False,
                        "terminal": True,
                        "error": "DB update failed after successful generateAccessToken",
                        "status_code": 200,
                    }

                logger.info(f"Token generated successfully. New expiry: {new_expires_at}")
                return {
                    "success": True,
                    "access_token": new_token,
                    "expires_at": new_expires_at.isoformat(),
                }

            if response.status_code == 200 and data.get("status") == "error":
                msg = data.get("message", "Unknown error")
                mark_renewal_failed()

                if "once every" in msg.lower() or "2 minutes" in msg.lower():
                    logger.warning(f"generateAccessToken rate-limited: {msg}")
                    return {
                        "success": False,
                        "terminal": False,
                        "error": f"Rate limited: {msg}",
                        "status_code": 200,
                        "retry_after": 130,
                    }

                if "invalid totp" in msg.lower():
                    logger.warning(f"generateAccessToken rejected TOTP: {msg}")
                    return {
                        "success": False,
                        "terminal": False,
                        "error": f"Invalid TOTP: {msg}",
                        "status_code": 200,
                    }

                logger.error(f"generateAccessToken error: {msg}")
                return {
                    "success": False,
                    "terminal": True,
                    "error": msg,
                    "status_code": 200,
                }

            logger.error(f"generateAccessToken returned unexpected response (HTTP {response.status_code})")
            return {
                "success": False,
                "terminal": False,
                "error": f"Unexpected response (HTTP {response.status_code})",
                "status_code": response.status_code,
            }

        except requests.exceptions.Timeout:
            logger.warning("generateAccessToken request timed out")
            return {
                "success": False,
                "terminal": False,
                "error": "Request timed out",
            }
        except Exception as e:
            logger.error(f"generateAccessToken request failed ({type(e).__name__})")
            return {
                "success": False,
                "terminal": False,
                "error": f"Request failed ({type(e).__name__})",
            }

    def renew_token_with_retry(
        self,
        max_attempts: int = 3,
        backoff_seconds: list = None,
    ) -> Dict[str, Any]:
        """
        Call renew_token() with retry on non-terminal failures.

        Args:
            max_attempts: Total attempts including the first
            backoff_seconds: Sleep durations between attempts; the last one is reused
                if there are more attempts than entries

        Returns:
            Dict with keys:
                success (bool)
                attempts (int): number of attempts made
                (plus all keys from renew_token() result)
        """
        if not backoff_seconds:
            backoff_seconds = [150, 180]

        attempt = 0
        last_result = None
        while attempt < max_attempts:
            attempt += 1
            logger.info(f"Token renewal attempt {attempt}/{max_attempts}")
            result = self.renew_token()
            last_result = result

            if result.get("success"):
                result["attempts"] = attempt
                return result

            if result.get("terminal"):
                logger.warning(f"Terminal failure on attempt {attempt}, not retrying: {result.get('error')}")
                result["attempts"] = attempt
                return result

            if attempt >= max_attempts:
                break

            sleep_for = result.get("retry_after") or backoff_seconds[min(attempt, len(backoff_seconds)) - 1]
            logger.info(f"Sleeping {sleep_for}s before next attempt")
            time.sleep(sleep_for)

        last_result["attempts"] = attempt
        return last_result

    def should_run_startup_catchup(self) -> bool:
        """
        Check if a catch-up renewal should run at service startup.

        Returns True if:
          - there is no valid token at all (cold start or expired while down), OR
          - there was no SUCCESSFUL renewal today (in TIMEZONE) AND the
            scheduled time for today has already passed
        """
        tz = ZoneInfo(config.TIMEZONE)

        status = get_token_status()
        if not status.get("has_token") or not status.get("is_valid"):
            logger.info("Startup catchup: no valid token, will run")
            return True

        now_local = datetime.now(tz)
        today_local = now_local.date()

        try:
            hour, minute = map(int, config.AUTO_RENEWAL_TIME.split(':'))
        except Exception:
            return False

        scheduled_time_today = now_local.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if now_local < scheduled_time_today:
            logger.debug("Startup catchup: scheduled time not yet reached today, skipping")
            return False

        # last_renewed_at is also stamped by failed attempts; only a success counts
        last_renewed_str = status.get("last_renewed_at")
        if not last_renewed_str or status.get("last_renewal_result") != 'success':
            logger.info("Startup catchup: no successful renewal recorded, will run")
            return True

        try:
            last_renewed_utc = datetime.fromisoformat(last_renewed_str.replace('Z', '+00:00'))
            if last_renewed_utc.tzinfo is None:
                last_renewed_utc = last_renewed_utc.replace(tzinfo=timezone.utc)
            last_renewed_local_date = last_renewed_utc.astimezone(tz).date()
        except Exception:
            logger.warning("Startup catchup: could not parse last_renewed_at, will run")
            return True

        if last_renewed_local_date < today_local:
            logger.info(f"Startup catchup: last renewal was {last_renewed_local_date}, will run")
            return True

        logger.debug("Startup catchup: already renewed today, skipping")
        return False

    def has_oauth_config(self) -> bool:
        """Check if OAuth configuration is available."""
        return bool(self.api_key and self.api_secret)

    def initiate_oauth_flow(self) -> Dict[str, Any]:
        """
        Initiate OAuth consent generation flow.

        Returns:
            Dict with consent URL and status
        """
        if not self.has_oauth_config():
            return {
                "success": False,
                "error": "OAuth configuration not available (API key/secret missing)"
            }

        try:
            url = "https://auth.dhan.co/app/generate-consent"
            headers = {
                'app_id': self.api_key,
                'app_secret': self.api_secret,
                'Content-Type': 'application/json'
            }

            params = {'client_id': self.client_id}

            start_time = time.time()
            with upstream_request("/app/generate-consent") as call:
                response = requests.post(url, headers=headers, params=params, timeout=10)
                call.status = response.status_code
            response_time_ms = int((time.time() - start_time) * 1000)

            # Log the OAuth initiation attempt
            log_api_request(
                endpoint="/auth/generate-consent",
                method="POST",
                request_params=params,
                response_status=response.status_code,
                response_time_ms=response_time_ms,
                dhanhq_api_call=True
            )

            if response.status_code == 200:
                data = response.json()
                if data.get("status") == "success":
                    # Individual flow returns consentAppId; Partner flow returns consentId
                    consent_app_id = data.get("consentAppId")
                    partner_consent_id = data.get("consentId")
                    auth_url = None
                    chosen_id = None
                    flow_type = None

                    if consent_app_id:
                        # Individual user API key flow (docs STEP 2 URL pattern)
                        chosen_id = consent_app_id
                        flow_type = "individual"
                        auth_url = f"https://auth.dhan.co/login/consentApp-login?consentAppId={consent_app_id}"
                    elif partner_consent_id:
                        # Partner flow (docs STEP 2 URL pattern)
                        chosen_id = partner_consent_id
                        flow_type = "partner"
                        auth_url = f"https://auth.dhan.co/consent-login?consentId={partner_consent_id}"
                    else:
                        logger.error("Consent generation response missing consent id fields")
                        return {"success": False, "error": "Consent generation response invalid"}

                    logger.info(f"OAuth consent generated successfully ({flow_type}) id: {chosen_id}")
                    return {
                        "success": True,
                        "consent_id": chosen_id,
                        "flow_type": flow_type,
                        "auth_url": auth_url,
                        "instructions": [
                            "1. Open the auth_url in a browser",
                            "2. Login with your Dhan credentials",
                            "3. Complete 2FA verification",
                            "4. Extract tokenId from redirect URL",
                            "5. Call /auth/complete-oauth with the tokenId"
                        ]
                    }
                else:
                    logger.error("OAuth consent generation failed")
                    return {"success": False, "error": "Consent generation failed"}
            else:
                logger.error(f"OAuth initiation failed with status {response.status_code}")
                return {"success": False, "error": f"HTTP {response.status_code}"}

        except Exception as e:
            logger.error(f"OAuth initiation error ({type(e).__name__})")
            return {"success": False, "error": "OAuth initiation request failed"}

    def complete_oauth_flow(self, token_id: str) -> Dict[str, Any]:
        """
        Complete OAuth flow by consuming consent with tokenId.

        Args:
            token_id: Token ID from OAuth redirect

        Returns:
            Dict with token and status
        """
        if not self.has_oauth_config():
            return {
                "success": False,
                "error": "OAuth configuration not available"
            }

        try:
            # Individual flow endpoint (docs): /app/consumeApp-consent
            # Older / partner may still accept /app/consume-consent; we'll try primary then fallback.
            base_headers = {
                'app_id': self.api_key,
                'app_secret': self.api_secret,
                'Content-Type': 'application/json'
            }
            endpoints = [
                'https://auth.dhan.co/app/consumeApp-consent',  # individual documented
                'https://auth.dhan.co/app/consume-consent'       # legacy / partner variant
            ]
            last_error = None
            data = None
            response = None
            for url in endpoints:
                try:
                    params = {'tokenId': token_id}
                    start_time = time.time()
                    with upstream_request(url.removeprefix('https://auth.dhan.co')) as call:
                        response = requests.post(url, headers=base_headers, params=params, timeout=10)
                        call.status = response.status_code
                    response_time_ms = int((time.time() - start_time) * 1000)
                    log_api_request(
                        endpoint=url.replace('https://auth.dhan.co',''),
                        method="POST",
                        request_params={"tokenId": "***"},
                        response_status=response.status_code,
                        response_time_ms=response_time_ms,
                        dhanhq_api_call=True
                    )
                    if response.status_code == 200:
                        data = response.json()
                        break
                    else:
                        last_error = f"HTTP {response.status_code} from {url}"
                except Exception as e:
                    last_error = f"Request failed ({type(e).__name__})"
            if data is None:
                logger.error(f"OAuth completion failed: {last_error}")
                return {"success": False, "error": last_error or 'Unknown completion error'}
            # Normalize keys (individual vs partner similar structure)

            access_token = data.get("accessToken")
            client_id = data.get("dhanClientId")
            client_name = data.get("dhanClientName")
            expiry_time = data.get("expiryTime")

            if access_token and client_id and str(client_id) != str(self.client_id):
                logger.error("OAuth completion returned a token for a different Dhan client ID; discarding it")
                return {"success": False, "error": "Token belongs to a different Dhan client ID"}

            if access_token and client_id:
                expires_at = _token_expiry(access_token, expiry_time)
                save_token(
                    access_token=access_token,
                    client_id=client_id,
                    client_name=client_name,
                    expires_at=expires_at,
                    auth_method='oauth'
                )
                logger.info("OAuth token saved successfully")
                return {
                    "success": True,
                    "access_token": access_token,
                    "client_id": client_id,
                    "client_name": client_name,
                    "expires_at": expires_at.isoformat() if expires_at else None
                }
            else:
                logger.error("OAuth response missing required fields")
                return {"success": False, "error": "Invalid OAuth response"}

        except Exception as e:
            logger.error(f"OAuth completion error ({type(e).__name__})")
            return {"success": False, "error": "OAuth completion failed"}

    def refresh_token_oauth(self) -> Optional[str]:
        """
        Refresh token using OAuth flow (simplified for automation).

        Returns:
            str or None: New access token if successful
        """
        logger.info("Automatic OAuth refresh not yet implemented")
        logger.info("Manual intervention required for token refresh")

        # For now, return None to indicate manual intervention needed
        # In future, this could implement browser automation
        return None

    def get_status(self) -> Dict[str, Any]:
        """
        Get comprehensive token status.

        Returns:
            Dict with detailed token status
        """
        status = get_token_status()

        # Add OAuth configuration status
        status["oauth_configured"] = self.has_oauth_config()

        # Add recommendations
        recommendations = []
        if not status["has_token"]:
            if config.DHANHQ_TOTP_SECRET and config.DHANHQ_PIN:
                recommendations.append("Run `dhan-token renew` or POST /api/v1/auth/test-renewal to generate a token")
            if status["oauth_configured"]:
                recommendations.append("Use /auth/initiate-oauth to start OAuth flow")
            recommendations.append("Use /auth/manual-token to provide token manually")
        elif status["requires_refresh"]:
            if status["oauth_configured"]:
                recommendations.append("OAuth refresh will be attempted automatically")
            recommendations.append("Consider providing new token manually if OAuth fails")

        status["recommendations"] = recommendations

        return status

    def force_refresh(self) -> Dict[str, Any]:
        """
        Force token refresh regardless of current status.

        Returns:
            Dict with refresh result
        """
        logger.info("Forcing token refresh...")

        if self.has_oauth_config():
            result = self.initiate_oauth_flow()
            if result["success"]:
                return {
                    "success": True,
                    "method": "oauth_initiated",
                    "message": "OAuth flow initiated - manual login required",
                    "auth_url": result["auth_url"]
                }
            else:
                return {
                    "success": False,
                    "method": "oauth_failed",
                    "error": result["error"]
                }
        else:
            return {
                "success": False,
                "method": "no_oauth_config",
                "message": "OAuth not configured - manual token required"
            }


# Global token manager instance
token_manager = TokenManager()
