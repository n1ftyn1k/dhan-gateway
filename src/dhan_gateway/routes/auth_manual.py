"""
Manual intervention OAuth routes.
Provides user-friendly browser-based OAuth flow for token generation.

Access is enforced app-wide by dhan_gateway.security: these pages need the
session cookie issued by /auth/login (or the API key header).
"""

import logging
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from flask import Blueprint, jsonify, redirect, render_template_string, request, session

from dhan_gateway.config import get_config
from dhan_gateway.security import SESSION_FLAG, api_key_matches, session_proof
from dhan_gateway.token_manager import token_manager

_config = get_config()

logger = logging.getLogger(__name__)

manual_auth_bp = Blueprint('manual_auth', __name__, url_prefix='/auth')

CONSENT_PENDING = 'consent_pending'
CONSENT_MAX_AGE_SECONDS = 15 * 60

# The pages are self-contained (inline CSS/JS, no external assets)
CONTENT_SECURITY_POLICY = (
    "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
    "connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
)


@manual_auth_bp.after_request
def harden_response(response):
    """Token pages must not be cached, framed, or leak their URL as a referer."""
    response.headers['Cache-Control'] = 'no-store'
    response.headers['X-Frame-Options'] = 'DENY'
    response.headers['Content-Security-Policy'] = CONTENT_SECURITY_POLICY
    response.headers['Referrer-Policy'] = 'no-referrer'
    return response


LOGIN_PAGE = """
<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <title>dhan-gateway sign in</title>
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <style>
        body { font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
               max-width: 420px; margin: 80px auto; padding: 20px; background: #f5f7fa; color: #2c3e50; }
        .card { background: white; border-radius: 10px; padding: 28px; box-shadow: 0 2px 12px rgba(0,0,0,0.08); }
        h1 { margin: 0 0 16px 0; font-size: 20px; }
        input { width: 100%; box-sizing: border-box; padding: 10px; font-size: 15px;
                border: 1px solid #cbd5e0; border-radius: 8px; }
        button { background: #3b82f6; color: white; border: none; padding: 12px 20px; font-size: 15px;
                 border-radius: 8px; cursor: pointer; width: 100%; margin-top: 12px; }
        .error { color: #991b1b; font-size: 14px; margin-bottom: 12px; }
    </style>
</head>
<body>
    <div class="card">
        <h1>dhan-gateway</h1>
        {% if error %}<div class="error">{{ error }}</div>{% endif %}
        <form method="post">
            <input type="password" name="api_key" placeholder="Gateway API key" autocomplete="off" autofocus required>
            <button type="submit">Sign in</button>
        </form>
    </div>
</body>
</html>
"""


MANUAL_AUTH_PAGE = """
<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <title>dhan-gateway token management</title>
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <style>
        body {
            font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
            max-width: 680px;
            margin: 40px auto;
            padding: 20px;
            background: #f5f7fa;
            color: #2c3e50;
        }
        .card { background: white; border-radius: 10px; padding: 28px; box-shadow: 0 2px 12px rgba(0,0,0,0.08); }
        h1 { margin: 0 0 4px 0; font-size: 22px; color: #1a202c; }
        .subtitle { color: #718096; font-size: 13px; margin-bottom: 20px; }
        .badge {
            display: inline-block;
            padding: 6px 14px;
            border-radius: 20px;
            font-size: 13px;
            font-weight: 600;
            letter-spacing: 0.3px;
        }
        .badge.active { background: #d1fae5; color: #065f46; }
        .badge.expiring_soon { background: #fef3c7; color: #92400e; }
        .badge.critical { background: #fee2e2; color: #991b1b; }
        .badge.expired { background: #fee2e2; color: #991b1b; }
        .row { display: flex; justify-content: space-between; padding: 10px 0; border-bottom: 1px solid #edf2f7; font-size: 14px; }
        .row:last-of-type { border-bottom: none; }
        .label { color: #718096; }
        .value { color: #2d3748; font-weight: 500; font-variant-numeric: tabular-nums; }
        .countdown {
            font-size: 28px;
            font-weight: 700;
            text-align: center;
            padding: 16px 0 8px;
            font-variant-numeric: tabular-nums;
        }
        .countdown.active { color: #065f46; }
        .countdown.expiring_soon { color: #92400e; }
        .countdown.critical, .countdown.expired { color: #991b1b; }
        .progress-bar { background: #edf2f7; height: 10px; border-radius: 5px; overflow: hidden; margin: 8px 0 20px; }
        .progress-fill { height: 100%; transition: width 0.5s ease; }
        .progress-fill.active { background: #10b981; }
        .progress-fill.expiring_soon { background: #f59e0b; }
        .progress-fill.critical, .progress-fill.expired { background: #ef4444; }
        button {
            background: #3b82f6; color: white; border: none; padding: 12px 20px;
            font-size: 15px; border-radius: 8px; cursor: pointer; width: 100%;
            margin-top: 8px; font-weight: 500;
        }
        button:hover { background: #2563eb; }
        button.secondary { background: #6b7280; }
        button.secondary:hover { background: #4b5563; }
        .meta-section { margin-top: 18px; padding-top: 14px; border-top: 2px solid #edf2f7; }
    </style>
</head>
<body>
    <div class="card">
        <h1>DhanHQ Token Management</h1>
        <div class="subtitle">Auto-renewal status and manual controls</div>

        <div style="text-align: center; margin: 14px 0;">
            <span id="badge" class="badge expired">Loading...</span>
        </div>

        <div class="countdown expired" id="countdown">--:--:--</div>
        <div class="progress-bar"><div id="progress" class="progress-fill expired" style="width: 0%;"></div></div>

        <div class="row"><span class="label">Expires (local)</span><span class="value" id="expires_ist">&mdash;</span></div>
        <div class="row"><span class="label">Expires (UTC)</span><span class="value" id="expires_utc">&mdash;</span></div>

        <div class="meta-section">
            <div class="row"><span class="label">Auth method</span><span class="value" id="auth_method">&mdash;</span></div>
            <div class="row"><span class="label">Last renewal</span><span class="value" id="last_renewed">&mdash;</span></div>
            <div class="row"><span class="label">Renewal count</span><span class="value" id="renewal_count">0</span></div>
            <div class="row"><span class="label">Next renewal</span><span class="value" id="next_renewal">&mdash;</span></div>
        </div>

        <button onclick="window.location.href='/auth/initiate'">Generate New Token</button>
        <button class="secondary" onclick="refreshNow()">Refresh Status</button>
        <form method="post" action="/auth/logout"><button class="secondary" type="submit">Sign out</button></form>
    </div>

<script>
let currentExpirySeconds = 0;
let currentBadge = 'expired';

function formatDuration(totalSeconds) {
    if (totalSeconds <= 0) return "00h 00m 00s";
    const h = Math.floor(totalSeconds / 3600);
    const m = Math.floor((totalSeconds % 3600) / 60);
    const s = totalSeconds % 60;
    return String(h).padStart(2,'0') + 'h ' + String(m).padStart(2,'0') + 'm ' + String(s).padStart(2,'0') + 's';
}

function applyBadgeClass(el, newClass) {
    el.classList.remove('active', 'expiring_soon', 'critical', 'expired');
    el.classList.add(newClass);
}

function updateDisplay(data) {
    const badge = document.getElementById('badge');
    const badgeLabels = {active: '\u2713 Active', expiring_soon: '\u26a0 Expiring Soon', critical: '\u23f0 Critical', expired: '\u2717 Expired'};
    badge.textContent = badgeLabels[data.status_badge] || data.status_badge;
    applyBadgeClass(badge, data.status_badge);

    const cd = document.getElementById('countdown');
    applyBadgeClass(cd, data.status_badge);

    const pf = document.getElementById('progress');
    applyBadgeClass(pf, data.status_badge);
    pf.style.width = data.progress_pct + '%';

    document.getElementById('expires_ist').textContent = data.expires_at_ist || '\u2014';
    document.getElementById('expires_utc').textContent = data.expires_at_utc || '\u2014';
    document.getElementById('auth_method').textContent = data.auth_method || '\u2014';

    let lastTxt = data.last_renewed_at_ist || 'never';
    if (data.last_renewal_result) {
        const marker = data.last_renewal_result === 'success' ? '\u2713' : '\u2717';
        lastTxt = marker + ' ' + lastTxt + ' (' + data.last_renewal_result + ')';
    }
    document.getElementById('last_renewed').textContent = lastTxt;
    document.getElementById('renewal_count').textContent = data.renewal_count || 0;
    document.getElementById('next_renewal').textContent = data.next_renewal_ist || 'not scheduled';

    currentExpirySeconds = data.seconds_until_expiry;
    currentBadge = data.status_badge;
}

async function fetchStatus() {
    try {
        const resp = await fetch('/auth/manual/status.json', {cache: 'no-store'});
        const json = await resp.json();
        if (json.success) updateDisplay(json.data);
    } catch (e) {
        console.error('Failed to fetch status', e);
    }
}

function tick() {
    if (currentExpirySeconds > 0) currentExpirySeconds -= 1;
    document.getElementById('countdown').textContent = formatDuration(currentExpirySeconds);
}

function refreshNow() { fetchStatus(); }

fetchStatus();
setInterval(tick, 1000);
setInterval(fetchStatus, 10000);
</script>
</body>
</html>
"""


SUCCESS_PAGE = """
<!DOCTYPE html>
<html>
<head>
    <title>Token Generated Successfully</title>
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <style>
        body {
            font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Oxygen, Ubuntu, sans-serif;
            max-width: 600px;
            margin: 50px auto;
            padding: 20px;
            background: #f5f5f5;
        }
        .card {
            background: white;
            border-radius: 8px;
            padding: 30px;
            box-shadow: 0 2px 10px rgba(0,0,0,0.1);
            text-align: center;
        }
        h1 {
            color: #28a745;
            margin-bottom: 10px;
        }
        .success-icon {
            font-size: 64px;
            margin: 20px 0;
        }
        .info {
            background: #f8f9fa;
            padding: 15px;
            border-radius: 6px;
            margin: 20px 0;
            text-align: left;
        }
        button {
            background: #007bff;
            color: white;
            border: none;
            padding: 12px 24px;
            font-size: 16px;
            border-radius: 6px;
            cursor: pointer;
            margin: 10px 5px;
        }
        button:hover {
            background: #0056b3;
        }
    </style>
</head>
<body>
    <div class="card">
        <div class="success-icon">✓</div>
        <h1>Token Generated Successfully!</h1>

        <div class="info">
            <strong>Token Details:</strong><br>
            Client: {{ client_name }}<br>
            Expires: {{ expires_at }}<br>
            Valid for: 24 hours
        </div>

        <p>Your DhanHQ access token has been saved and is now active.</p>

        <button onclick="window.location.href='/'">Go to Service Home</button>
        <button onclick="window.location.href='/auth/manual'">Generate Another Token</button>
    </div>
</body>
</html>
"""


ERROR_PAGE = """
<!DOCTYPE html>
<html>
<head>
    <title>Token Generation Failed</title>
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <style>
        body {
            font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Oxygen, Ubuntu, sans-serif;
            max-width: 600px;
            margin: 50px auto;
            padding: 20px;
            background: #f5f5f5;
        }
        .card {
            background: white;
            border-radius: 8px;
            padding: 30px;
            box-shadow: 0 2px 10px rgba(0,0,0,0.1);
            text-align: center;
        }
        h1 {
            color: #dc3545;
            margin-bottom: 10px;
        }
        .error-icon {
            font-size: 64px;
            margin: 20px 0;
        }
        .error-message {
            background: #f8d7da;
            padding: 15px;
            border-radius: 6px;
            margin: 20px 0;
            text-align: left;
            border-left: 4px solid #dc3545;
        }
        button {
            background: #007bff;
            color: white;
            border: none;
            padding: 12px 24px;
            font-size: 16px;
            border-radius: 6px;
            cursor: pointer;
            margin: 10px 5px;
        }
        button:hover {
            background: #0056b3;
        }
    </style>
</head>
<body>
    <div class="card">
        <div class="error-icon">✗</div>
        <h1>Token Generation Failed</h1>

        <div class="error-message">
            <strong>Error:</strong><br>
            {{ error_message }}
        </div>

        <p>Please try again or contact support if the issue persists.</p>

        <button onclick="window.location.href='/auth/manual'">Try Again</button>
        <button onclick="window.location.href='/'">Go to Service Home</button>
    </div>
</body>
</html>
"""


def _build_status_payload(status: dict) -> dict:
    """Build the JSON payload for the /status.json endpoint from raw token status."""
    # Field names keep the historical _ist suffix; values are rendered in TIMEZONE
    ist = ZoneInfo(_config.TIMEZONE)
    tz_label = datetime.now(ist).tzname()
    now_utc = datetime.now(timezone.utc)

    payload = {
        "has_token": status.get("has_token", False),
        "is_valid": status.get("is_valid", False),
        "expires_at_utc": None,
        "expires_at_ist": None,
        "seconds_until_expiry": 0,
        "progress_pct": 0,
        "status_badge": "expired",
        "auth_method": status.get("auth_method"),
        "last_renewed_at_ist": None,
        "last_renewal_result": status.get("last_renewal_result"),
        "renewal_count": status.get("renewal_count", 0),
        "next_renewal_ist": None,
    }

    expires_at_str = status.get("expires_at")
    if expires_at_str:
        try:
            expires_at = datetime.fromisoformat(expires_at_str.replace('Z', '+00:00'))
            if expires_at.tzinfo is None:
                expires_at = expires_at.replace(tzinfo=timezone.utc)
            seconds_until = int((expires_at - now_utc).total_seconds())
            payload["expires_at_utc"] = expires_at.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
            payload["expires_at_ist"] = expires_at.astimezone(ist).strftime("%Y-%m-%d %H:%M:%S ") + tz_label
            payload["seconds_until_expiry"] = seconds_until

            total_secs = 24 * 3600
            pct = max(0, min(100, int((seconds_until / total_secs) * 100)))
            payload["progress_pct"] = pct

            hours_left = seconds_until / 3600
            if seconds_until <= 0:
                payload["status_badge"] = "expired"
            elif hours_left < 2:
                payload["status_badge"] = "critical"
            elif hours_left < 6:
                payload["status_badge"] = "expiring_soon"
            else:
                payload["status_badge"] = "active"
        except Exception as e:
            logger.warning(f"Could not parse expires_at for status payload: {e}")

    last_renewed_str = status.get("last_renewed_at")
    if last_renewed_str:
        try:
            last_dt = datetime.fromisoformat(last_renewed_str.replace('Z', '+00:00'))
            if last_dt.tzinfo is None:
                last_dt = last_dt.replace(tzinfo=timezone.utc)
            payload["last_renewed_at_ist"] = last_dt.astimezone(ist).strftime("%Y-%m-%d %H:%M:%S ") + tz_label
        except Exception:
            pass

    if _config.AUTO_RENEWAL_ENABLED:
        try:
            hour, minute = map(int, _config.AUTO_RENEWAL_TIME.split(':'))
            now_ist = datetime.now(ist)
            next_run = now_ist.replace(hour=hour, minute=minute, second=0, microsecond=0)
            if next_run <= now_ist:
                next_run = next_run + timedelta(days=1)
            payload["next_renewal_ist"] = next_run.strftime("%Y-%m-%d %H:%M:%S ") + tz_label
        except Exception:
            pass

    return payload


@manual_auth_bp.route('/manual/status.json', methods=['GET'])
def manual_status_json():
    """Return current token status as JSON for client-side polling."""
    try:
        status = token_manager.get_status()
        payload = _build_status_payload(status)
        return jsonify({
            "success": True,
            "data": payload,
            "timestamp": time.time(),
        }), 200
    except Exception as e:
        logger.error(f"Error building status payload ({type(e).__name__})")
        return jsonify({
            "success": False,
            "error": "Internal server error",
            "timestamp": time.time(),
        }), 500


@manual_auth_bp.route('/login', methods=['GET', 'POST'])
def login():
    """Exchange the gateway API key for a signed session cookie (browser pages only)."""
    if request.method == 'POST':
        if api_key_matches(request.form.get('api_key')):
            session.clear()
            session[SESSION_FLAG] = session_proof()
            session.permanent = True
            return redirect('/docs' if _config.DEMO or request.args.get('next') == '/docs' else '/auth/manual')
        logger.warning("Failed browser login attempt")
        return render_template_string(LOGIN_PAGE, error="Invalid API key"), 401
    return render_template_string(LOGIN_PAGE, error=None)


@manual_auth_bp.route('/logout', methods=['POST'])
def logout():
    """Clear the browser session."""
    session.clear()
    return redirect('/auth/login')


@manual_auth_bp.route('/manual', methods=['GET'])
def manual_auth_page():
    """Display the manual token management page. Data is fetched via AJAX from /auth/manual/status.json."""
    return render_template_string(MANUAL_AUTH_PAGE)


@manual_auth_bp.route('/initiate', methods=['GET'])
def initiate_manual_oauth():
    """
    Initiate OAuth flow and redirect user to DhanHQ login.
    """
    try:
        result = token_manager.initiate_oauth_flow()

        if result["success"]:
            auth_url = result["auth_url"]
            # Dhan's consent flow has no `state` parameter to round-trip, so the
            # callback is bound to this browser session instead.
            session[CONSENT_PENDING] = time.time()
            logger.info("Manual OAuth initiated, redirecting to Dhan login")
            return redirect(auth_url)
        else:
            error_msg = result.get("error", "Failed to initiate OAuth")
            logger.error(f"OAuth initiation failed: {error_msg}")
            return render_template_string(ERROR_PAGE, error_message=error_msg), 500

    except Exception as e:
        logger.error(f"Error initiating manual OAuth ({type(e).__name__})")
        return render_template_string(ERROR_PAGE, error_message="Internal server error"), 500


@manual_auth_bp.route('/callback', methods=['GET'])
def oauth_callback():
    """
    OAuth callback endpoint - receives tokenId from DhanHQ.
    """
    try:
        token_id = request.args.get('tokenId')

        started = session.pop(CONSENT_PENDING, None)
        if not isinstance(started, (int, float)) or time.time() - started > CONSENT_MAX_AGE_SECONDS:
            logger.warning("Callback received without a login started from this browser session")
            return render_template_string(
                ERROR_PAGE,
                error_message="This login was not started from this browser session. Please try again."
            ), 400

        if not token_id:
            logger.error("Callback received without tokenId")
            return render_template_string(
                ERROR_PAGE,
                error_message="No tokenId received from DhanHQ. Please try again."
            ), 400

        logger.info("Callback received with tokenId")

        # Complete OAuth flow
        result = token_manager.complete_oauth_flow(token_id)

        if result["success"]:
            logger.info("OAuth completed successfully")
            return render_template_string(
                SUCCESS_PAGE,
                client_name=result.get('client_name', 'Unknown'),
                expires_at=result.get('expires_at', 'N/A')
            )
        else:
            error_msg = result.get("error", "Failed to complete OAuth")
            logger.error(f"OAuth completion failed: {error_msg}")
            return render_template_string(ERROR_PAGE, error_message=error_msg), 500

    except Exception as e:
        logger.error(f"Error in OAuth callback ({type(e).__name__})")
        return render_template_string(ERROR_PAGE, error_message="Internal server error"), 500
