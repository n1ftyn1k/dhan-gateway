"""Unit tests for TokenManager.renew_token()."""
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch


class TestRenewToken:
    def _make_manager(self):
        from dhan_gateway.token_manager import TokenManager
        return TokenManager()

    @patch('dhan_gateway.token_manager.update_token_renewal')
    @patch('dhan_gateway.token_manager.generate_current_totp', create=True)
    @patch('dhan_gateway.token_manager.requests.post')
    def test_renew_token_success(self, mock_post, mock_totp, mock_update):
        """Successful generation returns new token and updates DB."""
        mock_totp.return_value = {"success": True, "code": "123456"}
        new_expiry = "2026-04-07T03:40:01.074"
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {
            "accessToken": "new_jwt_token",
            "expiryTime": new_expiry,
            "dhanClientId": "1000000001",
            "dhanClientName": "Test User",
        }
        mock_post.return_value = mock_response
        mock_update.return_value = True

        mgr = self._make_manager()
        result = mgr.renew_token()

        assert result["success"] is True
        assert result["access_token"] == "new_jwt_token"
        assert "expires_at" in result
        mock_update.assert_called_once()

    @patch('dhan_gateway.token_manager.mark_renewal_failed')
    @patch('dhan_gateway.token_manager.generate_current_totp', create=True)
    @patch('dhan_gateway.token_manager.requests.post')
    def test_renew_token_invalid_totp_is_retryable(self, mock_post, mock_totp, mock_fail):
        """200 with 'Invalid TOTP' returns terminal=False (retry may find fresh window)."""
        mock_totp.return_value = {"success": True, "code": "123456"}
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {"status": "error", "message": "Invalid TOTP"}
        mock_post.return_value = mock_response

        mgr = self._make_manager()
        result = mgr.renew_token()

        assert result["success"] is False
        assert result["terminal"] is False
        assert "invalid totp" in result["error"].lower()
        mock_fail.assert_called_once()

    @patch('dhan_gateway.token_manager.mark_renewal_failed')
    @patch('dhan_gateway.token_manager.generate_current_totp', create=True)
    @patch('dhan_gateway.token_manager.requests.post')
    def test_renew_token_rate_limited_has_retry_after(self, mock_post, mock_totp, mock_fail):
        """200 with 'once every 2 minutes' returns retry_after and terminal=False."""
        mock_totp.return_value = {"success": True, "code": "123456"}
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {
            "status": "error",
            "message": "Token can be generated once every 2 minutes.",
        }
        mock_post.return_value = mock_response

        mgr = self._make_manager()
        result = mgr.renew_token()

        assert result["success"] is False
        assert result["terminal"] is False
        assert result["retry_after"] == 130
        mock_fail.assert_called_once()

    @patch('dhan_gateway.token_manager.mark_renewal_failed')
    @patch('dhan_gateway.token_manager.generate_current_totp', create=True)
    @patch('dhan_gateway.token_manager.requests.post')
    def test_renew_token_wrong_pin_is_terminal(self, mock_post, mock_totp, mock_fail):
        """200 with other 'status=error' message (e.g., wrong PIN) is terminal."""
        mock_totp.return_value = {"success": True, "code": "123456"}
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {"status": "error", "message": "Invalid PIN"}
        mock_post.return_value = mock_response

        mgr = self._make_manager()
        result = mgr.renew_token()

        assert result["success"] is False
        assert result["terminal"] is True
        mock_fail.assert_called_once()

    @patch('dhan_gateway.token_manager.generate_current_totp', create=True)
    @patch('dhan_gateway.token_manager.requests.post')
    def test_renew_token_timeout_is_retryable(self, mock_post, mock_totp):
        """Timeout returns terminal=False (caller should retry)."""
        import requests as req
        mock_totp.return_value = {"success": True, "code": "123456"}
        mock_post.side_effect = req.exceptions.Timeout("timed out")

        mgr = self._make_manager()
        result = mgr.renew_token()

        assert result["success"] is False
        assert result["terminal"] is False

    @patch('dhan_gateway.token_manager.generate_current_totp', create=True)
    def test_renew_token_totp_generation_failure(self, mock_totp):
        """If TOTP generation fails, return terminal failure without calling Dhan."""
        mock_totp.return_value = {"success": False, "error": "TOTP secret not configured"}
        mgr = self._make_manager()
        result = mgr.renew_token()
        assert result["success"] is False
        assert result["terminal"] is True
        assert "totp" in result["error"].lower()

    @patch('dhan_gateway.token_manager.config')
    def test_renew_token_missing_config(self, mock_config):
        """Missing DHANHQ_TOTP_SECRET or DHANHQ_PIN returns terminal failure."""
        mock_config.DHANHQ_TOTP_SECRET = None
        mock_config.DHANHQ_PIN = "1234"
        mgr = self._make_manager()
        result = mgr.renew_token()
        assert result["success"] is False
        assert result["terminal"] is True
        assert "not configured" in result["error"].lower()


class TestRenewWithRetry:
    def _make_manager(self):
        from dhan_gateway.token_manager import TokenManager
        return TokenManager()

    @patch('dhan_gateway.token_manager.time.sleep')
    @patch.object(__import__('dhan_gateway.token_manager', fromlist=['TokenManager']).TokenManager, 'renew_token')
    def test_retry_succeeds_on_first_attempt(self, mock_renew, mock_sleep):
        mock_renew.return_value = {"success": True, "access_token": "t", "expires_at": "x"}
        mgr = self._make_manager()
        result = mgr.renew_token_with_retry(max_attempts=3, backoff_seconds=[120, 180])
        assert result["success"] is True
        assert result["attempts"] == 1
        mock_sleep.assert_not_called()

    @patch('dhan_gateway.token_manager.time.sleep')
    @patch.object(__import__('dhan_gateway.token_manager', fromlist=['TokenManager']).TokenManager, 'renew_token')
    def test_retry_succeeds_on_third_attempt(self, mock_renew, mock_sleep):
        mock_renew.side_effect = [
            {"success": False, "terminal": False, "error": "timeout"},
            {"success": False, "terminal": False, "error": "timeout"},
            {"success": True, "access_token": "t", "expires_at": "x"},
        ]
        mgr = self._make_manager()
        result = mgr.renew_token_with_retry(max_attempts=3, backoff_seconds=[120, 180])
        assert result["success"] is True
        assert result["attempts"] == 3
        assert mock_sleep.call_count == 2
        mock_sleep.assert_any_call(120)
        mock_sleep.assert_any_call(180)

    @patch('dhan_gateway.token_manager.time.sleep')
    @patch.object(__import__('dhan_gateway.token_manager', fromlist=['TokenManager']).TokenManager, 'renew_token')
    def test_retry_stops_on_terminal_failure(self, mock_renew, mock_sleep):
        mock_renew.return_value = {"success": False, "terminal": True, "error": "401", "status_code": 401}
        mgr = self._make_manager()
        result = mgr.renew_token_with_retry(max_attempts=3, backoff_seconds=[120, 180])
        assert result["success"] is False
        assert result["attempts"] == 1  # did not retry
        mock_sleep.assert_not_called()

    @patch('dhan_gateway.token_manager.time.sleep')
    @patch.object(__import__('dhan_gateway.token_manager', fromlist=['TokenManager']).TokenManager, 'renew_token')
    def test_retry_exhausted(self, mock_renew, mock_sleep):
        mock_renew.return_value = {"success": False, "terminal": False, "error": "timeout"}
        mgr = self._make_manager()
        result = mgr.renew_token_with_retry(max_attempts=3, backoff_seconds=[120, 180])
        assert result["success"] is False
        assert result["attempts"] == 3
        assert mock_sleep.call_count == 2

    @patch('dhan_gateway.token_manager.time.sleep')
    @patch.object(__import__('dhan_gateway.token_manager', fromlist=['TokenManager']).TokenManager, 'renew_token')
    def test_retry_respects_retry_after(self, mock_renew, mock_sleep):
        mock_renew.side_effect = [
            {"success": False, "terminal": False, "error": "rate", "status_code": 429, "retry_after": 45},
            {"success": True, "access_token": "t", "expires_at": "x"},
        ]
        mgr = self._make_manager()
        result = mgr.renew_token_with_retry(max_attempts=3, backoff_seconds=[120, 180])
        assert result["success"] is True
        mock_sleep.assert_called_once_with(45)


class TestSecretsStayOutOfErrorsAndLogs:
    @patch('dhan_gateway.token_manager.generate_current_totp')
    @patch('dhan_gateway.token_manager.requests.post')
    def test_connection_error_does_not_leak_pin_or_totp(self, mock_post, mock_totp, caplog):
        """requests exceptions embed the request URL, which carries pin and totp."""
        import requests as req

        from dhan_gateway.token_manager import TokenManager, config
        mock_totp.return_value = {"success": True, "code": "987654"}
        mock_post.side_effect = req.exceptions.ConnectionError(
            f"Max retries exceeded with url: /app/generateAccessToken?pin={config.DHANHQ_PIN}&totp=987654"
        )

        result = TokenManager().renew_token()

        assert result["success"] is False
        assert result["terminal"] is False
        for secret in ("987654", f"pin={config.DHANHQ_PIN}"):
            assert secret not in result["error"]
            assert secret not in caplog.text


class TestStartupCatchup:
    @patch('dhan_gateway.token_manager.get_token_status')
    def test_runs_when_there_is_no_valid_token(self, mock_status, no_token_status):
        from dhan_gateway.token_manager import TokenManager
        mock_status.return_value = no_token_status
        assert TokenManager().should_run_startup_catchup() is True

    @patch('dhan_gateway.token_manager.get_token_status')
    def test_skips_when_already_renewed_today(self, mock_status, active_token_status):
        from dhan_gateway.token_manager import TokenManager
        mock_status.return_value = active_token_status
        assert TokenManager().should_run_startup_catchup() is False


class TestTokenExpiry:
    def test_prefers_jwt_exp_claim(self):
        import base64
        import json

        from dhan_gateway.token_manager import _token_expiry
        claims = base64.urlsafe_b64encode(json.dumps({"exp": 1735701400}).encode()).decode().rstrip("=")
        expires = _token_expiry(f"eyJhbGciOiJIUzUxMiJ9.{claims}.sig", "2025-01-01T09:00:00.000")
        assert expires == datetime.fromtimestamp(1735701400, tz=timezone.utc)

    def test_falls_back_to_expiry_time_as_indian_time(self):
        from dhan_gateway.token_manager import _token_expiry
        expires = _token_expiry("not-a-jwt", "2025-01-01T09:00:00.000")
        assert expires == datetime(2025, 1, 1, 3, 30, tzinfo=timezone.utc)

    def test_unknown_expiry(self):
        from dhan_gateway.token_manager import _token_expiry
        assert _token_expiry("not-a-jwt", None) is None
        assert _token_expiry("not-a-jwt", "soon") is None
