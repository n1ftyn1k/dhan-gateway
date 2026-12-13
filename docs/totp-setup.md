# Setting up TOTP for automatic token renewal

Dhan access tokens are valid for 24 hours. Dhan's [Generate Token API](https://docs.dhanhq.co/api/v2/authentication/generate-token) creates a new one from three things: your **client ID**, your **Dhan PIN**, and a **TOTP code**. dhan-gateway computes the TOTP code itself from the TOTP *secret*, so it can renew the token every day with nobody at a keyboard.

## 1. Enable TOTP on your Dhan account

These are the steps from Dhan's [authentication docs](https://docs.dhanhq.co/api/v2/authentication) ("Setup TOTP"). The exact menu wording on Dhan Web can change; the docs are the source of truth.

1. Log in to [web.dhan.co](https://web.dhan.co/) and open the **DhanHQ Trading APIs** section (Profile → Trading & Data APIs).
2. Select **Setup TOTP**.
3. Confirm with the OTP sent to your mobile/email.
4. Dhan shows a QR code **and a text code**. The text code is the TOTP secret. **Copy it now** — this is the value the gateway needs, and you may not be shown it again.
5. Also scan the QR (or type the code) into an authenticator app on your phone, so you can still log in to Dhan yourself.
6. Confirm by entering the first 6-digit code from the authenticator app.

If you only captured the QR code: it encodes a URI like `otpauth://totp/...?secret=ABCDEFGH...&issuer=...`. The `secret=` parameter is the value you need. Any QR reader that shows raw text will reveal it.

If TOTP is already enabled and you no longer have the secret, you will most likely have to set TOTP up again on Dhan to obtain a new one (and then update your authenticator app too).

## 2. Give the secret to the gateway

In `.env`:

```dotenv
DHANHQ_CLIENT_ID=1000000001
DHANHQ_PIN=<your Dhan PIN>
DHANHQ_TOTP_SECRET=<the Base32 text code from step 4>
```

Daily auto-renewal switches on by itself once the secret and PIN are both set (`AUTO_RENEWAL_ENABLED=false` turns it off).

The secret is Base32: letters `A–Z` and digits `2–7`. Spaces are ignored.

## 3. Verify

```bash
docker compose up -d
docker compose exec gateway dhan-token renew     # one generateAccessToken call
docker compose exec gateway dhan-token status    # "is_valid": true
```

or over HTTP:

```bash
curl -X POST -H "X-API-Key: $KEY" http://127.0.0.1:5003/api/v1/auth/test-renewal
```

## Troubleshooting

| Symptom | Cause |
| --- | --- |
| `Invalid TOTP` | Wrong secret, or the host clock is off. TOTP needs the clock within a few seconds of real time; make sure NTP is running. The gateway retries this error because a fresh 30-second window often fixes it. |
| `Rate limited` / "once every 2 minutes" | Dhan allows one token generation per 2 minutes. Wait and retry; don't loop. |
| `Invalid TOTP secret` in logs | `DHANHQ_TOTP_SECRET` is not valid Base32 (you may have pasted the whole `otpauth://` URI, or a 6-digit code). |
| Renewal works but other tools stop working | Expected: Dhan keeps only one active token per account. Point the other tools at the gateway, or have them read the token with `dhan-token get`. |
| Any other error (e.g. wrong PIN) | Treated as terminal: the gateway stops retrying so it cannot lock your account, and sends a failure notification. |

## Security

The TOTP secret plus your PIN and client ID are sufficient to create a trading session. Keep `.env` readable only by you (`chmod 600 .env`), never commit it, and never paste the secret into an issue. dhan-gateway has no endpoint or command that outputs the secret or a TOTP code, and never logs them.
