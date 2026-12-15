"""
Authentication API routes for dhan-gateway.

Provides endpoints for token management, OAuth flow, and authentication status.
Request bodies are never written to the request log: they carry tokens.
"""

import logging
import time
from typing import Any, Dict

from flask import Blueprint, jsonify, request

from dhan_gateway.database import log_api_request
from dhan_gateway.notifier import send_test_notification, send_token_refresh_reminder
from dhan_gateway.token_manager import token_manager

# Setup logging
logger = logging.getLogger(__name__)

# Create blueprint
auth_bp = Blueprint('auth', __name__, url_prefix='/api/v1/auth')


def _log_request(endpoint: str, params: Dict = None, response_status: int = None,
                response_time_ms: int = None, error_message: str = None) -> None:
    """Log API request details."""
    try:
        log_api_request(
            endpoint=endpoint,
            method=request.method,
            request_params=params,
            response_status=response_status,
            response_time_ms=response_time_ms,
            cache_hit=False,
            error_message=error_message,
            dhanhq_api_call=False
        )
    except Exception as e:
        logger.error(f"Failed to log request ({type(e).__name__})")


def _create_error_response(message: str, status_code: int = 400) -> tuple:
    """Create standardized error response."""
    return jsonify({
        'success': False,
        'error': message,
        'timestamp': time.time()
    }), status_code


def _create_success_response(data: Any) -> tuple:
    """Create standardized success response."""
    response = {
        'success': True,
        'data': data,
        'timestamp': time.time()
    }
    return jsonify(response), 200


@auth_bp.route('/status', methods=['GET'])
def get_token_status():
    """
    Get current token status and authentication information.

    Returns:
        JSON response with token status details
    """
    start_time = time.time()
    endpoint = '/auth/status'

    try:
        status = token_manager.get_status()

        response_time_ms = int((time.time() - start_time) * 1000)
        _log_request(endpoint, {}, 200, response_time_ms)

        return _create_success_response(status)

    except Exception as e:
        response_time_ms = int((time.time() - start_time) * 1000)
        error_msg = f"Failed to get token status ({type(e).__name__})"
        _log_request(endpoint, {}, 500, response_time_ms, error_message=error_msg)
        logger.error(error_msg)
        return _create_error_response("Internal server error", 500)


@auth_bp.route('/manual-token', methods=['POST'])
def save_manual_token():
    """
    Save manually provided access token.

    Request Body:
        {
            "access_token": "jwt_token_here",
            "client_name": "optional_client_name",
            "expires_hours": 24  // optional, defaults to 24
        }

    Returns:
        JSON response with save status
    """
    start_time = time.time()
    endpoint = '/auth/manual-token'

    try:
        data = request.get_json(silent=True)
        if not data or not isinstance(data, dict):
            _log_request(endpoint, {}, 400, error_message="Missing request body")
            return _create_error_response("A JSON object is required as the request body")

        access_token = data.get('access_token')
        if not access_token or not isinstance(access_token, str):
            _log_request(endpoint, {}, 400, error_message="Missing access_token")
            return _create_error_response("access_token is required")

        client_name = data.get('client_name')
        expires_hours = data.get('expires_hours', 24)

        # Validate expires_hours
        if not isinstance(expires_hours, (int, float)) or expires_hours <= 0:
            _log_request(endpoint, {}, 400, error_message="Invalid expires_hours")
            return _create_error_response("expires_hours must be a positive number")

        # Validate token format (basic JWT check)
        if not access_token.startswith('eyJ'):
            _log_request(endpoint, {}, 400, error_message="Invalid token format")
            return _create_error_response("Invalid JWT token format")

        # Validate the token by making a test API call
        is_valid, validation_result = token_manager.validate_token(access_token)
        if not is_valid:
            error_msg = f"Token validation failed: {validation_result.get('error', 'Unknown error')}"
            _log_request(endpoint, {}, 400, error_message=error_msg)
            return _create_error_response(error_msg)

        # Save the token
        success = token_manager.save_manual_token(access_token, client_name, expires_hours)
        if not success:
            _log_request(endpoint, {}, 500, error_message="Failed to save token")
            return _create_error_response("Failed to save token", 500)

        result = {
            "message": "Token saved successfully",
            "client_name": client_name,
            "expires_hours": expires_hours,
            "validation_result": validation_result
        }

        response_time_ms = int((time.time() - start_time) * 1000)
        _log_request(endpoint, {"token_provided": True}, 200, response_time_ms)

        return _create_success_response(result)

    except Exception as e:
        response_time_ms = int((time.time() - start_time) * 1000)
        error_msg = f"Failed to save manual token ({type(e).__name__})"
        _log_request(endpoint, {}, 500, response_time_ms, error_message=error_msg)
        logger.error(error_msg)
        return _create_error_response("Internal server error", 500)


@auth_bp.route('/initiate-oauth', methods=['POST'])
def initiate_oauth():
    """
    Initiate OAuth consent generation flow.

    Returns:
        JSON response with OAuth URL and instructions
    """
    start_time = time.time()
    endpoint = '/auth/initiate-oauth'

    try:
        result = token_manager.initiate_oauth_flow()

        response_time_ms = int((time.time() - start_time) * 1000)

        if result["success"]:
            _log_request(endpoint, {}, 200, response_time_ms)
            return _create_success_response(result)
        else:
            _log_request(endpoint, {}, 400, response_time_ms, error_message=result.get("error"))
            return _create_error_response(result.get("error", "OAuth initiation failed"))

    except Exception as e:
        response_time_ms = int((time.time() - start_time) * 1000)
        error_msg = f"Failed to initiate OAuth ({type(e).__name__})"
        _log_request(endpoint, {}, 500, response_time_ms, error_message=error_msg)
        logger.error(error_msg)
        return _create_error_response("Internal server error", 500)


@auth_bp.route('/complete-oauth', methods=['POST'])
def complete_oauth():
    """
    Complete OAuth flow with tokenId from redirect.

    Request Body:
        {
            "token_id": "token_id_from_redirect_url"
        }

    Returns:
        JSON response with new access token details
    """
    start_time = time.time()
    endpoint = '/auth/complete-oauth'

    try:
        data = request.get_json(silent=True)
        if not data or not isinstance(data, dict):
            _log_request(endpoint, {}, 400, error_message="Missing request body")
            return _create_error_response("A JSON object is required as the request body")

        token_id = data.get('token_id')
        if not token_id or not isinstance(token_id, str):
            _log_request(endpoint, {}, 400, error_message="Missing token_id")
            return _create_error_response("token_id is required")

        result = token_manager.complete_oauth_flow(token_id)

        response_time_ms = int((time.time() - start_time) * 1000)

        if result["success"]:
            # Don't log the actual token for security
            log_data = {"token_id_provided": True, "success": True}
            _log_request(endpoint, log_data, 200, response_time_ms)

            # Remove sensitive data from response
            response_data = result.copy()
            response_data["access_token"] = "***saved***"  # Don't return the actual token

            return _create_success_response(response_data)
        else:
            _log_request(endpoint, {"token_id_provided": True}, 400, response_time_ms,
                        error_message=result.get("error"))
            return _create_error_response(result.get("error", "OAuth completion failed"))

    except Exception as e:
        response_time_ms = int((time.time() - start_time) * 1000)
        error_msg = f"Failed to complete OAuth ({type(e).__name__})"
        _log_request(endpoint, {}, 500, response_time_ms, error_message=error_msg)
        logger.error(error_msg)
        return _create_error_response("Internal server error", 500)


@auth_bp.route('/refresh-token', methods=['POST'])
def refresh_token():
    """
    Force token refresh.

    Returns:
        JSON response with refresh result
    """
    start_time = time.time()
    endpoint = '/auth/refresh-token'

    try:
        result = token_manager.force_refresh()

        response_time_ms = int((time.time() - start_time) * 1000)

        if result["success"]:
            _log_request(endpoint, {}, 200, response_time_ms)
            return _create_success_response(result)
        else:
            _log_request(endpoint, {}, 400, response_time_ms, error_message=result.get("error"))
            return _create_error_response(result.get("error", "Token refresh failed"))

    except Exception as e:
        response_time_ms = int((time.time() - start_time) * 1000)
        error_msg = f"Failed to refresh token ({type(e).__name__})"
        _log_request(endpoint, {}, 500, response_time_ms, error_message=error_msg)
        logger.error(error_msg)
        return _create_error_response("Internal server error", 500)


@auth_bp.route('/test-renewal', methods=['POST'])
def test_renewal():
    """
    Trigger a single generateAccessToken call (TOTP + PIN) right now.

    WARNING: On success, this replaces the active token (Dhan invalidates the old one).
    Use this once to validate your TOTP secret and PIN before enabling the scheduled
    auto-renewal job. Dhan allows one generation every 2 minutes.

    Returns:
        JSON response with renewal result (raw token_manager.renew_token() output)
    """
    start_time = time.time()
    endpoint = '/auth/test-renewal'

    try:
        result = token_manager.renew_token()
        response_time_ms = int((time.time() - start_time) * 1000)

        log_data = {"terminal": result.get("terminal"), "status_code": result.get("status_code")}
        _log_request(endpoint, log_data, 200 if result["success"] else 400, response_time_ms,
                     error_message=None if result["success"] else result.get("error"))

        if result["success"]:
            safe_result = {k: v for k, v in result.items() if k != "access_token"}
            safe_result["access_token"] = "***saved***"
            return _create_success_response(safe_result)
        else:
            return _create_error_response(
                f"Renewal failed: {result.get('error', 'unknown')}",
                400 if result.get("terminal") else 500,
            )

    except Exception as e:
        response_time_ms = int((time.time() - start_time) * 1000)
        error_msg = f"Test renewal failed ({type(e).__name__})"
        _log_request(endpoint, {}, 500, response_time_ms, error_message=error_msg)
        logger.error(error_msg)
        return _create_error_response("Internal server error", 500)


@auth_bp.route('/validate-token', methods=['POST'])
def validate_token():
    """
    Validate a specific token without saving it.

    Request Body:
        {
            "access_token": "jwt_token_to_validate"
        }

    Returns:
        JSON response with validation result
    """
    start_time = time.time()
    endpoint = '/auth/validate-token'

    try:
        data = request.get_json(silent=True)
        if not data or not isinstance(data, dict):
            _log_request(endpoint, {}, 400, error_message="Missing request body")
            return _create_error_response("A JSON object is required as the request body")

        access_token = data.get('access_token')
        if not access_token or not isinstance(access_token, str):
            _log_request(endpoint, {}, 400, error_message="Missing access_token")
            return _create_error_response("access_token is required")

        # Validate the token
        is_valid, validation_result = token_manager.validate_token(access_token)

        result = {
            "is_valid": is_valid,
            "validation_result": validation_result
        }

        response_time_ms = int((time.time() - start_time) * 1000)
        _log_request(endpoint, {"token_provided": True}, 200, response_time_ms)

        return _create_success_response(result)

    except Exception as e:
        response_time_ms = int((time.time() - start_time) * 1000)
        error_msg = f"Failed to validate token ({type(e).__name__})"
        _log_request(endpoint, {}, 500, response_time_ms, error_message=error_msg)
        logger.error(error_msg)
        return _create_error_response("Internal server error", 500)


@auth_bp.route('/test-notification', methods=['POST'])
def test_notification():
    """Send a test message on every channel in NOTIFY_CHANNELS."""
    start_time = time.time()
    endpoint = '/auth/test-notification'

    try:
        success = send_test_notification()
        response_time_ms = int((time.time() - start_time) * 1000)

        if success:
            _log_request(endpoint, {}, 200, response_time_ms)
            return _create_success_response({'message': 'Test notification sent'})
        _log_request(endpoint, {}, 500, response_time_ms, error_message='Failed to send test notification')
        return _create_error_response('No notification delivered. Check NOTIFY_CHANNELS and the logs.', 500)

    except Exception as e:
        response_time_ms = int((time.time() - start_time) * 1000)
        error_msg = f"Failed to send test notification ({type(e).__name__})"
        _log_request(endpoint, {}, 500, response_time_ms, error_message=error_msg)
        logger.error(error_msg)
        return _create_error_response("Internal server error", 500)


@auth_bp.route('/send-token-reminder', methods=['POST'])
def send_token_reminder():
    """Send the token refresh reminder with current token status."""
    start_time = time.time()
    endpoint = '/auth/send-token-reminder'

    try:
        status = token_manager.get_status()
        success = send_token_refresh_reminder(status)
        response_time_ms = int((time.time() - start_time) * 1000)

        if success:
            _log_request(endpoint, {}, 200, response_time_ms)
            return _create_success_response({
                'message': 'Token refresh reminder sent',
                'token_status': {
                    'has_token': status.get('has_token'),
                    'is_valid': status.get('is_valid'),
                    'expires_at': status.get('expires_at'),
                    'requires_refresh': status.get('requires_refresh')
                },
            })
        _log_request(endpoint, {}, 500, response_time_ms, error_message='Failed to send reminder')
        return _create_error_response('No notification delivered. Check NOTIFY_CHANNELS and the logs.', 500)

    except Exception as e:
        response_time_ms = int((time.time() - start_time) * 1000)
        error_msg = f"Failed to send reminder ({type(e).__name__})"
        _log_request(endpoint, {}, 500, response_time_ms, error_message=error_msg)
        logger.error(error_msg)
        return _create_error_response("Internal server error", 500)
