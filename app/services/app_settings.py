"""Encrypted instance settings & auto-bootstrapped secrets (Phase 2E).

Provides:
- Fernet envelope encryption (`encrypt_secret` / `decrypt_secret`) keyed by
  `APP_ENCRYPTION_KEY` (with a deterministic fallback derived from `DATABASE_URL`
  for zero-config self-hosted installs).
- Auto-bootstrapped `NOTIFICATION_ACTION_SECRET` and P-256 VAPID keypairs stored
  in the `app_settings` table on first use so Native PWA Push and one-tap digest
  actions work out of the box without manual secret copy/pasting.
"""

from __future__ import annotations

import base64
import hashlib
import logging
import secrets
import threading

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from app.config import get_settings
from app.db import get_conn

logger = logging.getLogger(__name__)

_CACHE_LOCK = threading.Lock()
_SETTING_CACHE: dict[str, str] = {}
_FALLBACK_WARNED = False

KEY_ACTION_SECRET = "notification_action_secret"
KEY_VAPID_PUBLIC = "vapid_public_key"
KEY_VAPID_PRIVATE = "vapid_private_key"


def clear_settings_cache() -> None:
    """Clear in-memory cached instance settings (useful in tests)."""
    with _CACHE_LOCK:
        _SETTING_CACHE.clear()


def _derive_fernet_key() -> bytes:
    """Return a valid 32-byte URL-safe base64 Fernet key."""
    global _FALLBACK_WARNED
    settings = get_settings()
    raw = (settings.app_encryption_key or "").strip()
    if raw:
        # Accept a valid Fernet key directly, or derive a deterministic 32-byte key from any passphrase
        try:
            Fernet(raw.encode("ascii"))
            return raw.encode("ascii")
        except Exception:
            digest = hashlib.sha256(raw.encode("utf-8")).digest()
            return base64.urlsafe_b64encode(digest)

    if settings.app_env == "prod" and not _FALLBACK_WARNED:
        _FALLBACK_WARNED = True
        logger.warning(
            "APP_ENCRYPTION_KEY is not set; deriving token-vault key from DATABASE_URL. "
            "Set APP_ENCRYPTION_KEY in OpenBao/env for independent key rotation."
        )
    digest = hashlib.sha256(f"fb-token-vault-v1:{settings.database_url}".encode("utf-8")).digest()
    return base64.urlsafe_b64encode(digest)


def _fernet() -> Fernet:
    return Fernet(_derive_fernet_key())


def encrypt_secret(plaintext: str) -> str:
    """Encrypt a secret string for storage in PostgreSQL."""
    return _fernet().encrypt(plaintext.encode("utf-8")).decode("ascii")


def decrypt_secret(ciphertext: str) -> str:
    """Decrypt a secret string stored in PostgreSQL."""
    try:
        return _fernet().decrypt(ciphertext.encode("ascii")).decode("utf-8")
    except InvalidToken as exc:
        raise ValueError("Unable to decrypt stored secret; check APP_ENCRYPTION_KEY.") from exc


def get_app_setting(key: str) -> str | None:
    """Read a setting from `app_settings` (auto-decrypting if marked encrypted)."""
    with _CACHE_LOCK:
        if key in _SETTING_CACHE:
            return _SETTING_CACHE[key]

    with get_conn() as conn:
        row = conn.execute(
            "SELECT value, encrypted FROM app_settings WHERE key = %s",
            (key,),
        ).fetchone()
    if not row:
        return None
    val = decrypt_secret(row["value"]) if row["encrypted"] else str(row["value"])
    with _CACHE_LOCK:
        _SETTING_CACHE[key] = val
    return val


def set_app_setting(key: str, value: str, *, encrypted: bool = False) -> str:
    """Upsert a setting into `app_settings`."""
    stored = encrypt_secret(value) if encrypted else value
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO app_settings (key, value, encrypted, updated_at)
            VALUES (%s, %s, %s, now())
            ON CONFLICT (key) DO UPDATE SET
                value = EXCLUDED.value,
                encrypted = EXCLUDED.encrypted,
                updated_at = now()
            """,
            (key, stored, encrypted),
        )
        conn.commit()
    with _CACHE_LOCK:
        _SETTING_CACHE[key] = value
    return value


def _insert_setting_if_missing(key: str, value: str, *, encrypted: bool = False) -> str:
    """Concurrency-safe insert-if-missing, returning the authoritative stored value."""
    stored = encrypt_secret(value) if encrypted else value
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO app_settings (key, value, encrypted, updated_at)
            VALUES (%s, %s, %s, now())
            ON CONFLICT (key) DO NOTHING
            """,
            (key, stored, encrypted),
        )
        conn.commit()
        row = conn.execute(
            "SELECT value, encrypted FROM app_settings WHERE key = %s",
            (key,),
        ).fetchone()
    final_val = decrypt_secret(row["value"]) if row["encrypted"] else str(row["value"])
    with _CACHE_LOCK:
        _SETTING_CACHE[key] = final_val
    return final_val


def generate_vapid_keypair() -> tuple[str, str]:
    """Generate a P-256 (SECP256R1) VAPID keypair compatible with Web Push & pywebpush.

    Returns:
        (public_key_b64url, private_key_pem)
    """
    # RFC 8292 (Web Push VAPID) strictly requires P-256 (SECP256R1); browsers reject larger curves.
    private_key = ec.generate_private_key(ec.SECP256R1())  # nosemgrep: python.cryptography.security.insufficient-ec-key-size.insufficient-ec-key-size
    pub_bytes = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.X962,
        format=serialization.PublicFormat.UncompressedPoint,
    )
    pub_b64 = base64.urlsafe_b64encode(pub_bytes).decode("ascii").rstrip("=")
    priv_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("ascii")
    return pub_b64, priv_pem


def get_or_create_action_secret() -> str:
    """Return the HMAC signing secret (env override -> DB auto-bootstrapped -> fallback)."""
    settings = get_settings()
    env_secret = (settings.notification_action_secret or "").strip()
    if env_secret:
        return env_secret

    try:
        existing = get_app_setting(KEY_ACTION_SECRET)
        if existing:
            return existing
        generated = secrets.token_urlsafe(48)
        return _insert_setting_if_missing(KEY_ACTION_SECRET, generated, encrypted=True)
    except Exception as exc:
        logger.debug(  # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure
            "Falling back to derived action secret (app_settings unavailable: %s)", type(exc).__name__
        )
        return hashlib.sha256(f"fb-notif-action:{settings.database_url}".encode("utf-8")).hexdigest()


def get_or_create_vapid_keys() -> tuple[str, str]:
    """Return (vapid_public_key, vapid_private_key), auto-generating & persisting on first use."""
    settings = get_settings()
    env_pub = (settings.vapid_public_key or "").strip()
    env_priv = (settings.vapid_private_key or "").strip()
    if env_pub and env_priv:
        return env_pub, env_priv

    try:
        pub = get_app_setting(KEY_VAPID_PUBLIC)
        priv = get_app_setting(KEY_VAPID_PRIVATE)
        if pub and priv:
            return pub, priv

        gen_pub, gen_priv = generate_vapid_keypair()
        with get_conn() as conn:
            conn.execute(
                """
                INSERT INTO app_settings (key, value, encrypted, updated_at)
                VALUES (%s, %s, FALSE, now()), (%s, %s, TRUE, now())
                ON CONFLICT (key) DO NOTHING
                """,
                (KEY_VAPID_PUBLIC, gen_pub, KEY_VAPID_PRIVATE, encrypt_secret(gen_priv)),
            )
            conn.commit()
            rows = conn.execute(
                "SELECT key, value, encrypted FROM app_settings WHERE key IN (%s, %s)",
                (KEY_VAPID_PUBLIC, KEY_VAPID_PRIVATE),
            ).fetchall()
        found = {
            r["key"]: (decrypt_secret(r["value"]) if r["encrypted"] else str(r["value"]))
            for r in rows
        }
        pub_final = found.get(KEY_VAPID_PUBLIC) or gen_pub
        priv_final = found.get(KEY_VAPID_PRIVATE) or gen_priv
        with _CACHE_LOCK:
            _SETTING_CACHE[KEY_VAPID_PUBLIC] = pub_final
            _SETTING_CACHE[KEY_VAPID_PRIVATE] = priv_final
        logger.info("Auto-bootstrapped VAPID P-256 keypair in app_settings for Native PWA Web Push.")
        return pub_final, priv_final
    except Exception as exc:
        logger.debug("Unable to auto-bootstrap VAPID keys (app_settings unavailable): %s", exc)
        return "", ""
