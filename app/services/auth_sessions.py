"""Built-in portable password hashing (scrypt), HttpOnly DB sessions, rate limiting, and first-run setup."""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from app.config import get_settings
from app.db import get_conn, is_pool_initialized
from app.services.household import invalidate_household_cache, normalize_circle

SESSION_COOKIE_NAME = "fb_session"

# Memory-hard scrypt parameters (stdlib, zero C-wheel arm64 build issues)
_SCRYPT_N = 16384
_SCRYPT_R = 8
_SCRYPT_P = 1
_SCRYPT_DKLEN = 32

# Simple thread-safe sliding-window login rate limiter (10 failed attempts / 5 min)
_RL_LOCK = threading.Lock()
_FAILED_ATTEMPTS: dict[str, list[float]] = {}
_RL_WINDOW_SECONDS = 300.0
_RL_MAX_FAILURES = 10


def hash_password(password: str) -> str:
    if not password or len(password) < 8:
        raise ValueError("Password must be at least 8 characters long.")
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        dklen=_SCRYPT_DKLEN,
    )
    return (
        f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}$"
        f"{base64.b64encode(salt).decode('ascii')}${base64.b64encode(dk).decode('ascii')}"
    )


def verify_password(password: str, stored_hash: str | None) -> bool:
    if not password or not stored_hash:
        return False
    try:
        parts = stored_hash.split("$")
        if len(parts) != 6 or parts[0] != "scrypt":
            return False
        n, r, p = int(parts[1]), int(parts[2]), int(parts[3])
        salt = base64.b64decode(parts[4].encode("ascii"))
        expected = base64.b64decode(parts[5].encode("ascii"))
        actual = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=n,
            r=r,
            p=p,
            dklen=len(expected),
        )
        return hmac.compare_digest(actual, expected)
    except Exception:
        return False


def _hash_session_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def check_login_rate_limit(key: str) -> bool:
    """Return True if login attempt is allowed, False if temporarily rate-limited."""
    now = time.monotonic()
    with _RL_LOCK:
        stamps = [t for t in _FAILED_ATTEMPTS.get(key, []) if (now - t) < _RL_WINDOW_SECONDS]
        _FAILED_ATTEMPTS[key] = stamps
        return len(stamps) < _RL_MAX_FAILURES


def record_login_failure(key: str) -> None:
    now = time.monotonic()
    with _RL_LOCK:
        stamps = [t for t in _FAILED_ATTEMPTS.get(key, []) if (now - t) < _RL_WINDOW_SECONDS]
        stamps.append(now)
        _FAILED_ATTEMPTS[key] = stamps


def clear_login_failures(key: str) -> None:
    with _RL_LOCK:
        _FAILED_ATTEMPTS.pop(key, None)


def needs_initial_setup() -> bool:
    """True when running in `builtin` auth mode and no active member has a password configured yet."""
    if not is_pool_initialized():
        return False
    try:
        with get_conn() as conn:
            row = conn.execute(
                """
                SELECT COUNT(*)::int AS cnt
                FROM household_members
                WHERE active = true
                  AND password_hash IS NOT NULL
                  AND password_hash <> ''
                """
            ).fetchone()
        return int(row["cnt"] if row else 0) == 0
    except Exception:
        return False


def complete_initial_setup(
    *,
    username: str,
    display_name: str,
    password: str,
) -> dict[str, Any]:
    """Create or activate the first admin user with a password during first-run setup."""
    if not needs_initial_setup():
        raise PermissionError("Initial setup has already been completed.")

    uname = normalize_circle(username, "")
    if not uname:
        raise ValueError("Username must be 2-32 lowercase letters, digits, hyphens, or underscores.")
    dname = display_name.strip()
    if not dname:
        raise ValueError("Display name is required.")
    pw_hash = hash_password(password)

    with get_conn() as conn:
        row = conn.execute(
            """
            INSERT INTO household_members (username, display_name, circles, is_admin, active, password_hash)
            VALUES (%s, %s, ARRAY['admins','parents','household'], true, true, %s)
            ON CONFLICT (username) DO UPDATE SET
                display_name = EXCLUDED.display_name,
                circles = ARRAY['admins','parents','household'],
                is_admin = true,
                active = true,
                password_hash = EXCLUDED.password_hash
            RETURNING username, display_name, circles, is_admin, active
            """,
            (uname, dname, pw_hash),
        ).fetchone()
        conn.commit()
    invalidate_household_cache()
    return dict(row)


def set_member_password(username: str, password: str) -> bool:
    uname = (username or "").strip().lower()
    if not uname:
        return False
    pw_hash = hash_password(password)
    with get_conn() as conn:
        row = conn.execute(
            """
            UPDATE household_members
            SET password_hash = %s
            WHERE lower(username) = %s OR lower(display_name) = %s
            RETURNING username
            """,
            (pw_hash, uname, uname),
        ).fetchone()
        conn.commit()
    return row is not None


def authenticate_password(username: str, password: str) -> dict[str, Any] | None:
    key = (username or "").strip().lower()
    if not key or not password:
        return None
    with get_conn() as conn:
        row = conn.execute(
            """
            SELECT username, display_name, circles, is_admin, active, password_hash
            FROM household_members
            WHERE lower(username) = %s OR lower(display_name) = %s
            ORDER BY (lower(username) = %s) DESC
            LIMIT 1
            """,
            (key, key, key),
        ).fetchone()
    if not row or not row.get("active", True):
        return None
    if not verify_password(password, row.get("password_hash")):
        return None
    return {
        "username": row["username"],
        "display_name": row["display_name"],
        "circles": list(row.get("circles") or ["household"]),
        "is_admin": bool(row.get("is_admin")),
    }


def create_session(username: str, *, user_agent: str | None = None) -> str:
    raw_token = secrets.token_urlsafe(32)
    token_hash = _hash_session_token(raw_token)
    ttl_days = max(1, int(get_settings().auth_session_ttl_days))
    expires_at = datetime.now(timezone.utc) + timedelta(days=ttl_days)
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO user_sessions (token_hash, username, expires_at, user_agent)
            VALUES (%s, %s, %s, %s)
            """,
            (token_hash, username, expires_at, (user_agent or "")[:240] or None),
        )
        conn.commit()
    return raw_token


def resolve_session_username(raw_token: str | None) -> str | None:
    if not raw_token or not is_pool_initialized():
        return None
    token_hash = _hash_session_token(raw_token)
    try:
        with get_conn() as conn:
            row = conn.execute(
                """
                SELECT username
                FROM user_sessions
                WHERE token_hash = %s
                  AND expires_at > now()
                """,
                (token_hash,),
            ).fetchone()
        return str(row["username"]) if row else None
    except Exception:
        return None


def delete_session(raw_token: str | None) -> None:
    if not raw_token or not is_pool_initialized():
        return
    token_hash = _hash_session_token(raw_token)
    try:
        with get_conn() as conn:
            conn.execute("DELETE FROM user_sessions WHERE token_hash = %s", (token_hash,))
            conn.commit()
    except Exception:
        pass
