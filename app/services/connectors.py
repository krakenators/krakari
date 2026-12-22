"""Zero-Friction OAuth 2.0 + PKCE Connector Vault & Registry (Phase 2E).

Separates platform-level OAuth configuration (registered once by the operator)
from 1-click per-user account connections stored encrypted in `user_connectors`.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import secrets
import time
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlencode

import httpx

from app.config import get_settings
from app.db import get_conn
from app.services.app_settings import (
    decrypt_secret,
    encrypt_secret,
    get_or_create_action_secret,
)

logger = logging.getLogger(__name__)

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_REVOKE_URL = "https://oauth2.googleapis.com/revoke"
GOOGLE_USERINFO_URL = "https://www.googleapis.com/oauth2/v2/userinfo"

SUPPORTED_PROVIDERS: dict[str, dict[str, Any]] = {
    "google": {
        "provider": "google",
        "display_name": "Google (Calendar & Gmail)",
        "description": "Live Calendar events in Today's Briefing & chat, plus Gmail search and draft replies.",
        "capabilities": ["calendar", "gmail"],
    }
}


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _pkce_pair() -> tuple[str, str]:
    verifier = _b64url(secrets.token_bytes(32))
    challenge = _b64url(hashlib.sha256(verifier.encode("ascii")).digest())
    return verifier, challenge


def _sign_oauth_state(payload: dict[str, Any]) -> str:
    body = _b64url(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    key = get_or_create_action_secret().encode("utf-8")
    sig = _b64url(hmac.new(key, body.encode("ascii"), hashlib.sha256).digest())
    return f"{body}.{sig}"


def _verify_oauth_state(token: str) -> dict[str, Any] | None:
    if not token or "." not in token:
        return None
    body, sig = token.split(".", 1)
    key = get_or_create_action_secret().encode("utf-8")
    expected = _b64url(hmac.new(key, body.encode("ascii"), hashlib.sha256).digest())
    if not hmac.compare_digest(sig, expected):
        return None
    try:
        padded = body + "=" * (-len(body) % 4)
        data = json.loads(base64.urlsafe_b64decode(padded).decode("utf-8"))
    except Exception:
        return None
    if not isinstance(data, dict) or int(data.get("exp", 0)) < int(time.time()):
        return None
    return data


def _google_configured() -> bool:
    s = get_settings()
    return bool((s.google_oauth_client_id or "").strip() and (s.google_oauth_client_secret or "").strip())


def build_callback_url(provider: str, request_base_url: str | None = None) -> str:
    base = (get_settings().public_base_url or "").strip().rstrip("/")
    if not base and request_base_url:
        base = request_base_url.strip().rstrip("/")
    return f"{base}/api/connectors/{provider}/callback"


def list_user_connectors(username: str, request_base_url: str | None = None) -> list[dict[str, Any]]:
    """Return all supported connector providers along with `username`'s connection status."""
    rows_by_provider: dict[str, dict[str, Any]] = {}
    try:
        with get_conn() as conn:
            rows = conn.execute(
                """
                SELECT provider, status, account_email, account_name, scopes,
                       expires_at, updated_at
                FROM user_connectors
                WHERE lower(username) = lower(%s)
                """,
                (username,),
            ).fetchall()
        for r in rows:
            rows_by_provider[str(r["provider"]).lower()] = dict(r)
    except Exception as exc:
        logger.debug("user_connectors query unavailable: %s", exc)

    results: list[dict[str, Any]] = []
    for pid, meta in SUPPORTED_PROVIDERS.items():
        row = rows_by_provider.get(pid)
        configured = _google_configured() if pid == "google" else False
        results.append(
            {
                **meta,
                "configured": configured,
                "callback_url": build_callback_url(pid, request_base_url),
                "status": row["status"] if row else "disconnected",
                "connected": bool(row and row["status"] == "connected"),
                "account_email": row.get("account_email") if row else None,
                "account_name": row.get("account_name") if row else None,
                "scopes": list(row.get("scopes") or []) if row else [],
                "updated_at": (
                    row["updated_at"].isoformat()
                    if row and isinstance(row.get("updated_at"), datetime)
                    else None
                ),
            }
        )
    return results


def build_authorize_url(
    *,
    username: str,
    provider: str,
    request_base_url: str | None = None,
) -> str:
    """Create an OAuth 2.0 + PKCE authorization URL with a signed state token."""
    pid = provider.strip().lower()
    if pid != "google":
        raise ValueError(f"Unsupported connector provider: {provider}")
    settings = get_settings()
    client_id = (settings.google_oauth_client_id or "").strip()
    if not client_id or not (settings.google_oauth_client_secret or "").strip():
        raise ValueError(
            "Google OAuth is not configured yet. Set GOOGLE_OAUTH_CLIENT_ID and GOOGLE_OAUTH_CLIENT_SECRET."
        )

    redirect_uri = build_callback_url("google", request_base_url)
    verifier, challenge = _pkce_pair()
    state = _sign_oauth_state(
        {
            "u": username.strip(),
            "p": "google",
            "cv": verifier,
            "ru": redirect_uri,
            "exp": int(time.time()) + 600,
        }
    )
    params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": settings.google_oauth_scopes.strip(),
        "access_type": "offline",
        "prompt": "consent",
        "include_granted_scopes": "true",
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "state": state,
    }
    return f"{GOOGLE_AUTH_URL}?{urlencode(params)}"


def complete_oauth_callback(
    *,
    username: str,
    provider: str,
    code: str,
    state: str,
) -> dict[str, Any]:
    """Validate OAuth state, exchange authorization code + PKCE verifier, and store encrypted tokens."""
    pid = provider.strip().lower()
    if pid != "google":
        raise ValueError(f"Unsupported connector provider: {provider}")

    parsed = _verify_oauth_state(state)
    if not parsed or parsed.get("p") != pid:
        raise ValueError("Invalid or expired OAuth state. Please start the connection again.")
    if str(parsed.get("u", "")).lower() != username.strip().lower():
        raise ValueError("OAuth state user mismatch. Please reconnect while signed in as the same user.")

    settings = get_settings()
    token_resp = httpx.post(
        GOOGLE_TOKEN_URL,
        data={
            "client_id": settings.google_oauth_client_id.strip(),
            "client_secret": settings.google_oauth_client_secret.strip(),
            "code": code,
            "code_verifier": parsed["cv"],
            "grant_type": "authorization_code",
            "redirect_uri": parsed["ru"],
        },
        timeout=15.0,
        follow_redirects=False,
    )
    if token_resp.status_code >= 400:
        raise ValueError(f"Google token exchange failed ({token_resp.status_code}).")
    tok_data = token_resp.json()
    access_token = str(tok_data.get("access_token") or "").strip()
    refresh_token = str(tok_data.get("refresh_token") or "").strip()
    expires_in = int(tok_data.get("expires_in") or 3600)
    if not access_token:
        raise ValueError("Google did not return an access token.")

    # Preserve existing refresh_token if Google omitted one on re-consent
    if not refresh_token:
        existing = _load_connector_row(username, pid)
        if existing:
            try:
                old_tok = json.loads(decrypt_secret(existing["encrypted_tokens"]))
                refresh_token = str(old_tok.get("refresh_token") or "")
            except Exception:
                pass

    account_email: str | None = None
    account_name: str | None = None
    try:
        info_resp = httpx.get(
            GOOGLE_USERINFO_URL,
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=10.0,
            follow_redirects=False,
        )
        if info_resp.status_code == 200:
            info = info_resp.json()
            account_email = info.get("email")
            account_name = info.get("name")
    except Exception as exc:
        logger.warning("Failed to fetch Google userinfo: %s", exc)

    scopes = [s for s in str(tok_data.get("scope") or settings.google_oauth_scopes).split() if s]
    expires_at = datetime.now(timezone.utc) + timedelta(seconds=max(60, expires_in))
    encrypted = encrypt_secret(
        json.dumps(
            {
                "access_token": access_token,
                "refresh_token": refresh_token,
                "token_type": tok_data.get("token_type") or "Bearer",
            }
        )
    )

    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO user_connectors (
                username, provider, status, account_email, account_name,
                scopes, encrypted_tokens, expires_at, updated_at
            )
            VALUES (%s, %s, 'connected', %s, %s, %s, %s, %s, now())
            ON CONFLICT (username, provider) DO UPDATE SET
                status = 'connected',
                account_email = COALESCE(EXCLUDED.account_email, user_connectors.account_email),
                account_name = COALESCE(EXCLUDED.account_name, user_connectors.account_name),
                scopes = EXCLUDED.scopes,
                encrypted_tokens = EXCLUDED.encrypted_tokens,
                expires_at = EXCLUDED.expires_at,
                updated_at = now()
            """,
            (username.strip(), pid, account_email, account_name, scopes, encrypted, expires_at),
        )
        conn.commit()

    return {
        "provider": pid,
        "status": "connected",
        "account_email": account_email,
        "account_name": account_name,
        "scopes": scopes,
    }


def _load_connector_row(username: str, provider: str) -> dict[str, Any] | None:
    try:
        with get_conn() as conn:
            row = conn.execute(
                """
                SELECT id, username, provider, status, account_email, account_name,
                       scopes, encrypted_tokens, expires_at
                FROM user_connectors
                WHERE lower(username) = lower(%s) AND provider = %s
                """,
                (username, provider),
            ).fetchone()
        return dict(row) if row else None
    except Exception:
        return None


def get_valid_access_token(username: str, provider: str = "google") -> tuple[str, dict[str, Any]] | None:
    """Return a fresh `(access_token, row)` for `username`, auto-refreshing if near expiry."""
    row = _load_connector_row(username, provider)
    if not row or row.get("status") != "connected":
        return None

    try:
        tokens = json.loads(decrypt_secret(row["encrypted_tokens"]))
    except Exception as exc:
        logger.warning(  # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure
            "Failed to decrypt %s connector tokens for %s (%s)", provider, username, type(exc).__name__
        )
        return None

    access_token = str(tokens.get("access_token") or "")
    refresh_token = str(tokens.get("refresh_token") or "")
    expires_at = row.get("expires_at")
    now = datetime.now(timezone.utc)

    needs_refresh = (
        not access_token
        or not isinstance(expires_at, datetime)
        or expires_at <= now + timedelta(seconds=90)
    )
    if not needs_refresh:
        return access_token, row

    if not refresh_token or provider != "google":
        return (access_token, row) if access_token else None

    settings = get_settings()
    try:
        resp = httpx.post(
            GOOGLE_TOKEN_URL,
            data={
                "client_id": settings.google_oauth_client_id.strip(),
                "client_secret": settings.google_oauth_client_secret.strip(),
                "refresh_token": refresh_token,
                "grant_type": "refresh_token",
            },
            timeout=15.0,
            follow_redirects=False,
        )
        if resp.status_code >= 400:
            err_body = resp.text[:200]
            if "invalid_grant" in err_body:
                with get_conn() as conn:
                    conn.execute(
                        "UPDATE user_connectors SET status = 'needs_reauth', updated_at = now() WHERE id = %s::uuid",
                        (str(row["id"]),),
                    )
                    conn.commit()
            logger.warning(  # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure
                "Google token refresh failed for %s (%s)", username, resp.status_code
            )
            return None

        refreshed = resp.json()
        new_access = str(refreshed.get("access_token") or "").strip()
        if not new_access:
            return None
        new_expires = now + timedelta(seconds=max(60, int(refreshed.get("expires_in") or 3600)))
        new_encrypted = encrypt_secret(
            json.dumps(
                {
                    "access_token": new_access,
                    "refresh_token": refreshed.get("refresh_token") or refresh_token,
                    "token_type": refreshed.get("token_type") or "Bearer",
                }
            )
        )
        with get_conn() as conn:
            conn.execute(
                """
                UPDATE user_connectors
                SET encrypted_tokens = %s, expires_at = %s, status = 'connected', updated_at = now()
                WHERE id = %s::uuid
                """,
                (new_encrypted, new_expires, str(row["id"])),
            )
            conn.commit()
        return new_access, row
    except Exception as exc:
        logger.warning(  # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure
            "Google token refresh exception for %s (%s)", username, type(exc).__name__
        )
        return None


def disconnect_connector(username: str, provider: str) -> bool:
    """Best-effort revoke OAuth token at provider and delete the user's connector row."""
    pid = provider.strip().lower()
    row = _load_connector_row(username, pid)
    if not row:
        return False

    if pid == "google":
        try:
            tokens = json.loads(decrypt_secret(row["encrypted_tokens"]))
            tok = tokens.get("refresh_token") or tokens.get("access_token")
            if tok:
                httpx.post(GOOGLE_REVOKE_URL, params={"token": tok}, timeout=8.0, follow_redirects=False)
        except Exception:
            pass

    with get_conn() as conn:
        res = conn.execute(
            "DELETE FROM user_connectors WHERE lower(username) = lower(%s) AND provider = %s",
            (username, pid),
        )
        conn.commit()
    return (res.rowcount or 0) > 0
