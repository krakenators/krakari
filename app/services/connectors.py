"""Zero-Friction OAuth 2.0 + PKCE Connector Vault & Pluggable Provider Registry (Phase 2E/6D).

Separates platform-level OAuth configuration (registered once by the operator)
from 1-click per-user account connections stored encrypted in `user_connectors`.

New external integrations (Microsoft 365, Apple iCloud/CalDAV, Notion, Todoist,
Home Assistant) plug in by implementing `ConnectorProvider` and calling
`register_connector_provider(...)` — zero router or dispatch branching required.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import secrets
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any, Protocol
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


class ConnectorProvider(Protocol):
    """Pluggable connector contract for OAuth/token lifecycle, chat tools, and briefings."""

    provider: str
    display_name: str
    description: str
    capabilities: list[str]
    server_name: str

    def is_configured(self) -> bool:
        """Return True when platform-level credentials for this provider are configured."""
        ...

    def authorize_url(
        self,
        *,
        redirect_uri: str,
        state: str,
        code_challenge: str,
    ) -> str:
        """Build the provider's OAuth 2.0 + PKCE authorization redirect URL."""
        ...

    def exchange_code(
        self,
        *,
        code: str,
        code_verifier: str,
        redirect_uri: str,
    ) -> dict[str, Any]:
        """Exchange an OAuth authorization code for tokens and optional account profile info.

        Expected return keys:
          - access_token (str, required)
          - refresh_token (str, optional)
          - expires_in (int, default 3600)
          - token_type (str, default "Bearer")
          - scopes (list[str], optional)
          - account_email (str | None, optional)
          - account_name (str | None, optional)
        """
        ...

    def refresh_token(self, *, refresh_token: str) -> dict[str, Any] | None:
        """Refresh an expired OAuth token.

        Return a dict with `access_token`, optional `refresh_token`, `expires_in`, `token_type`,
        or `{"_needs_reauth": True}` if the grant was revoked, or `None` on transient error.
        """
        ...

    def revoke_token(self, *, tokens: dict[str, Any]) -> None:
        """Best-effort revoke active OAuth token(s) at the upstream provider."""
        ...

    def test_connection(self, username: str) -> dict[str, Any]:
        """Run a live health check for `username`'s connection."""
        ...

    def get_tools(self, username: str) -> tuple[list[dict[str, Any]], dict[str, Any], str]:
        """Return `(openai_tool_schemas, tool_map, system_prompt_snippet)` for `username`."""
        ...

    def call_tool(
        self,
        *,
        tool_name: str,
        arguments: dict[str, Any],
        current_user: str,
    ) -> dict[str, Any]:
        """Execute a connector tool on behalf of `current_user`."""
        ...

    def get_briefing_items(
        self,
        *,
        username: str | None,
        reference_date: date | None = None,
    ) -> list[dict[str, Any]]:
        """Return live today/upcoming briefing items (e.g. calendar events) for `username`."""
        ...


class GoogleConnectorProvider:
    """Built-in Google Workspace / Gmail + Calendar OAuth 2.0 + PKCE connector."""

    provider = "google"
    display_name = "Google (Calendar & Gmail)"
    description = "Live Calendar events in Today's Briefing & chat, plus Gmail search and draft replies."
    capabilities = ["calendar", "gmail"]
    server_name = "connector_google"

    def is_configured(self) -> bool:
        s = get_settings()
        return bool((s.google_oauth_client_id or "").strip() and (s.google_oauth_client_secret or "").strip())

    def authorize_url(
        self,
        *,
        redirect_uri: str,
        state: str,
        code_challenge: str,
    ) -> str:
        settings = get_settings()
        client_id = (settings.google_oauth_client_id or "").strip()
        if not client_id or not (settings.google_oauth_client_secret or "").strip():
            raise ValueError(
                "Google OAuth is not configured yet. Set GOOGLE_OAUTH_CLIENT_ID and GOOGLE_OAUTH_CLIENT_SECRET."
            )
        params = {
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": settings.google_oauth_scopes.strip(),
            "access_type": "offline",
            "prompt": "consent",
            "include_granted_scopes": "true",
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
            "state": state,
        }
        return f"{GOOGLE_AUTH_URL}?{urlencode(params)}"

    def exchange_code(
        self,
        *,
        code: str,
        code_verifier: str,
        redirect_uri: str,
    ) -> dict[str, Any]:
        settings = get_settings()
        token_resp = httpx.post(
            GOOGLE_TOKEN_URL,
            data={
                "client_id": settings.google_oauth_client_id.strip(),
                "client_secret": settings.google_oauth_client_secret.strip(),
                "code": code,
                "code_verifier": code_verifier,
                "grant_type": "authorization_code",
                "redirect_uri": redirect_uri,
            },
            timeout=15.0,
            follow_redirects=False,
        )
        if token_resp.status_code >= 400:
            raise ValueError(f"Google token exchange failed ({token_resp.status_code}).")
        tok_data = token_resp.json()
        access_token = str(tok_data.get("access_token") or "").strip()
        if not access_token:
            raise ValueError("Google did not return an access token.")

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
        return {
            "access_token": access_token,
            "refresh_token": str(tok_data.get("refresh_token") or "").strip(),
            "expires_in": int(tok_data.get("expires_in") or 3600),
            "token_type": tok_data.get("token_type") or "Bearer",
            "scopes": scopes,
            "account_email": account_email,
            "account_name": account_name,
        }

    def refresh_token(self, *, refresh_token: str) -> dict[str, Any] | None:
        settings = get_settings()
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
            if "invalid_grant" in resp.text[:200]:
                return {"_needs_reauth": True}
            logger.warning("Google OAuth refresh failed (%s)", resp.status_code)
            return None
        return dict(resp.json())

    def revoke_token(self, *, tokens: dict[str, Any]) -> None:
        tok = tokens.get("refresh_token") or tokens.get("access_token")
        if tok:
            httpx.post(GOOGLE_REVOKE_URL, params={"token": tok}, timeout=8.0, follow_redirects=False)

    def test_connection(self, username: str) -> dict[str, Any]:
        from app.services.google_connector import test_google_connector

        return test_google_connector(username)

    def get_tools(self, username: str) -> tuple[list[dict[str, Any]], dict[str, Any], str]:
        from app.services.google_connector import get_connector_tools_for_user

        return get_connector_tools_for_user(username)

    def call_tool(
        self,
        *,
        tool_name: str,
        arguments: dict[str, Any],
        current_user: str,
    ) -> dict[str, Any]:
        from app.services.google_connector import call_connector_tool

        return call_connector_tool(
            server_name=self.server_name,
            tool_name=tool_name,
            arguments=arguments,
            current_user=current_user,
        )

    def get_briefing_items(
        self,
        *,
        username: str | None,
        reference_date: date | None = None,
    ) -> list[dict[str, Any]]:
        from app.services.google_connector import get_google_calendar_today

        return get_google_calendar_today(username=username, reference_date=reference_date)


_CONNECTOR_PROVIDERS: dict[str, ConnectorProvider] = {
    "google": GoogleConnectorProvider(),
}

# Backwards-compatible metadata view derived from the registry
SUPPORTED_PROVIDERS: dict[str, dict[str, Any]] = {
    pid: {
        "provider": p.provider,
        "display_name": p.display_name,
        "description": p.description,
        "capabilities": list(p.capabilities),
    }
    for pid, p in _CONNECTOR_PROVIDERS.items()
}


def register_connector_provider(provider: ConnectorProvider) -> None:
    """Register a pluggable ConnectorProvider (e.g., microsoft, icloud, notion, home_assistant)."""
    pid = provider.provider.strip().lower()
    _CONNECTOR_PROVIDERS[pid] = provider
    SUPPORTED_PROVIDERS[pid] = {
        "provider": pid,
        "display_name": provider.display_name,
        "description": provider.description,
        "capabilities": list(provider.capabilities),
    }


def unregister_connector_provider(provider_id: str) -> None:
    pid = provider_id.strip().lower()
    _CONNECTOR_PROVIDERS.pop(pid, None)
    SUPPORTED_PROVIDERS.pop(pid, None)


def get_connector_provider(provider_id: str) -> ConnectorProvider | None:
    return _CONNECTOR_PROVIDERS.get(provider_id.strip().lower())


def list_connector_providers() -> list[ConnectorProvider]:
    return list(_CONNECTOR_PROVIDERS.values())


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


def build_callback_url(provider: str, request_base_url: str | None = None) -> str:
    base = (get_settings().public_base_url or "").strip().rstrip("/")
    if not base and request_base_url:
        base = request_base_url.strip().rstrip("/")
    return f"{base}/api/connectors/{provider}/callback"


def default_connector_config(provider: str) -> dict[str, Any]:
    pid = provider.strip().lower()
    if pid == "google":
        return {
            "sync_enabled": False,
            "gmail_label": "Krakari",
            "gmail_query": "",
            "default_visibility": "private",
            "sync_attachments": True,
            "drop_promotions": True,
            "max_daily_ingests": 50,
            "poll_interval_minutes": 15,
        }
    return {"sync_enabled": False, "default_visibility": "private", "poll_interval_minutes": 15}


def _merge_config(provider: str, saved: Any) -> dict[str, Any]:
    merged = default_connector_config(provider)
    if isinstance(saved, dict):
        merged.update(saved)
    return merged


def list_user_connectors(username: str, request_base_url: str | None = None) -> list[dict[str, Any]]:
    """Return all registered connector providers along with `username`'s connection status."""
    rows_by_provider: dict[str, dict[str, Any]] = {}
    try:
        with get_conn() as conn:
            rows = conn.execute(
                """
                SELECT provider, status, account_email, account_name, scopes,
                       config, sync_cursor, expires_at, updated_at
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
    for pid, impl in _CONNECTOR_PROVIDERS.items():
        row = rows_by_provider.get(pid)
        results.append(
            {
                "provider": pid,
                "display_name": impl.display_name,
                "description": impl.description,
                "capabilities": list(impl.capabilities),
                "configured": impl.is_configured(),
                "callback_url": build_callback_url(pid, request_base_url),
                "status": row["status"] if row else "disconnected",
                "connected": bool(row and row["status"] == "connected"),
                "account_email": row.get("account_email") if row else None,
                "account_name": row.get("account_name") if row else None,
                "scopes": list(row.get("scopes") or []) if row else [],
                "config": _merge_config(pid, row.get("config") if row else None),
                "sync_cursor": dict(row.get("sync_cursor") or {}) if row else {},
                "expires_at": (
                    row["expires_at"].isoformat()
                    if row and isinstance(row.get("expires_at"), datetime)
                    else None
                ),
                "updated_at": (
                    row["updated_at"].isoformat()
                    if row and isinstance(row.get("updated_at"), datetime)
                    else None
                ),
            }
        )
    return results


def list_all_connectors_admin() -> list[dict[str, Any]]:
    """Return metadata-only connector health rows across all household members.

    Security guarantee: NEVER selects or returns `encrypted_tokens`, OAuth tokens,
    or private email/calendar contents.
    """
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT username, provider, status, account_email, account_name,
                   scopes, config, sync_cursor, expires_at, updated_at
            FROM user_connectors
            ORDER BY lower(username) ASC, provider ASC
            """
        ).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        pid = str(r["provider"]).lower()
        out.append(
            {
                "username": r["username"],
                "provider": pid,
                "status": r["status"],
                "connected": r["status"] == "connected",
                "account_email": r.get("account_email"),
                "account_name": r.get("account_name"),
                "scopes": list(r.get("scopes") or []),
                "config": _merge_config(pid, r.get("config")),
                "sync_cursor": dict(r.get("sync_cursor") or {}),
                "expires_at": (
                    r["expires_at"].isoformat()
                    if isinstance(r.get("expires_at"), datetime)
                    else None
                ),
                "updated_at": (
                    r["updated_at"].isoformat()
                    if isinstance(r.get("updated_at"), datetime)
                    else None
                ),
            }
        )
    return out


def update_connector_config(username: str, provider: str, patch: dict[str, Any]) -> dict[str, Any]:
    """Update non-secret sync policy metadata (`config` JSONB) for `username`'s connector."""
    pid = provider.strip().lower()
    row = _load_connector_row(username, pid)
    if not row:
        raise ValueError(f"Connector '{pid}' is not connected for this user.")

    allowed_keys = {
        "sync_enabled",
        "gmail_label",
        "gmail_query",
        "default_visibility",
        "sync_attachments",
        "drop_promotions",
        "max_daily_ingests",
        "poll_interval_minutes",
    }
    current = _merge_config(pid, row.get("config"))
    for k, v in patch.items():
        if k not in allowed_keys or v is None:
            continue
        if k in ("sync_enabled", "sync_attachments", "drop_promotions"):
            current[k] = bool(v)
        elif k == "max_daily_ingests":
            current[k] = max(1, min(500, int(v)))
        elif k == "poll_interval_minutes":
            current[k] = max(5, min(1440, int(v)))
        elif k == "default_visibility":
            vis = str(v).strip().lower()
            current[k] = vis if vis in ("private", "household", "parents") else "private"
        else:
            current[k] = str(v).strip()[:160]

    with get_conn() as conn:
        conn.execute(
            """
            UPDATE user_connectors
            SET config = %s::jsonb, updated_at = now()
            WHERE id = %s::uuid
            """,
            (json.dumps(current), str(row["id"])),
        )
        conn.commit()
    return current


def update_connector_sync_cursor(username: str, provider: str, cursor: dict[str, Any]) -> None:
    """Persist incremental sync cursor metadata (`sync_cursor` JSONB)."""
    pid = provider.strip().lower()
    with get_conn() as conn:
        conn.execute(
            """
            UPDATE user_connectors
            SET sync_cursor = %s::jsonb, updated_at = now()
            WHERE lower(username) = lower(%s) AND provider = %s
            """,
            (json.dumps(cursor), username, pid),
        )
        conn.commit()


def build_authorize_url(
    *,
    username: str,
    provider: str,
    request_base_url: str | None = None,
) -> str:
    """Create an OAuth 2.0 + PKCE authorization URL with a signed state token."""
    pid = provider.strip().lower()
    impl = get_connector_provider(pid)
    if impl is None:
        raise ValueError(f"Unsupported connector provider: {provider}")

    redirect_uri = build_callback_url(pid, request_base_url)
    verifier, challenge = _pkce_pair()
    state = _sign_oauth_state(
        {
            "u": username.strip(),
            "p": pid,
            "cv": verifier,
            "ru": redirect_uri,
            "exp": int(time.time()) + 600,
        }
    )
    return impl.authorize_url(
        redirect_uri=redirect_uri,
        state=state,
        code_challenge=challenge,
    )


def complete_oauth_callback(
    *,
    username: str,
    provider: str,
    code: str,
    state: str,
) -> dict[str, Any]:
    """Validate OAuth state, exchange authorization code + PKCE verifier, and store encrypted tokens."""
    pid = provider.strip().lower()
    impl = get_connector_provider(pid)
    if impl is None:
        raise ValueError(f"Unsupported connector provider: {provider}")

    parsed = _verify_oauth_state(state)
    if not parsed or parsed.get("p") != pid:
        raise ValueError("Invalid or expired OAuth state. Please start the connection again.")
    if str(parsed.get("u", "")).lower() != username.strip().lower():
        raise ValueError("OAuth state user mismatch. Please reconnect while signed in as the same user.")

    exchanged = impl.exchange_code(
        code=code,
        code_verifier=str(parsed["cv"]),
        redirect_uri=str(parsed["ru"]),
    )
    access_token = str(exchanged.get("access_token") or "").strip()
    refresh_token = str(exchanged.get("refresh_token") or "").strip()
    expires_in = int(exchanged.get("expires_in") or 3600)
    if not access_token:
        raise ValueError(f"Provider '{pid}' did not return an access token.")

    # Preserve existing refresh_token if the provider omitted one on re-consent
    if not refresh_token:
        existing = _load_connector_row(username, pid)
        if existing:
            try:
                old_tok = json.loads(decrypt_secret(existing["encrypted_tokens"]))
                refresh_token = str(old_tok.get("refresh_token") or "")
            except Exception:
                pass

    account_email = exchanged.get("account_email")
    account_name = exchanged.get("account_name")
    scopes = list(exchanged.get("scopes") or [])
    expires_at = datetime.now(timezone.utc) + timedelta(seconds=max(60, expires_in))
    encrypted = encrypt_secret(
        json.dumps(
            {
                "access_token": access_token,
                "refresh_token": refresh_token,
                "token_type": exchanged.get("token_type") or "Bearer",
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
                       scopes, encrypted_tokens, config, sync_cursor, expires_at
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
    pid = provider.strip().lower()
    row = _load_connector_row(username, pid)
    if not row or row.get("status") != "connected":
        return None

    try:
        tokens = json.loads(decrypt_secret(row["encrypted_tokens"]))
    except Exception as exc:
        logger.warning("Failed to decrypt %s connector payload for %s (%s)", pid, username, type(exc).__name__)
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

    impl = get_connector_provider(pid)
    if not refresh_token or impl is None:
        return (access_token, row) if access_token else None

    try:
        refreshed = impl.refresh_token(refresh_token=refresh_token)
        if not refreshed:
            return None
        if refreshed.get("_needs_reauth"):
            with get_conn() as conn:
                conn.execute(
                    "UPDATE user_connectors SET status = 'needs_reauth', updated_at = now() WHERE id = %s::uuid",
                    (str(row["id"]),),
                )
                conn.commit()
            return None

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
        logger.warning("%s OAuth refresh exception for %s (%s)", pid, username, type(exc).__name__)
        return None


def test_connector(username: str, provider: str) -> dict[str, Any]:
    """Run the registered provider's connection health check for `username`."""
    impl = get_connector_provider(provider)
    if impl is None:
        raise ValueError(f"Unsupported connector provider: {provider}")
    return impl.test_connection(username)


def disconnect_connector(username: str, provider: str) -> bool:
    """Best-effort revoke OAuth token at provider and delete the user's connector row."""
    pid = provider.strip().lower()
    row = _load_connector_row(username, pid)
    if not row:
        return False

    impl = get_connector_provider(pid)
    if impl is not None:
        try:
            tokens = json.loads(decrypt_secret(row["encrypted_tokens"]))
            impl.revoke_token(tokens=tokens)
        except Exception:
            pass

    with get_conn() as conn:
        res = conn.execute(
            "DELETE FROM user_connectors WHERE lower(username) = lower(%s) AND provider = %s",
            (username, pid),
        )
        conn.commit()
    return (res.rowcount or 0) > 0


def get_all_connector_tools_for_user(
    username: str | None,
) -> tuple[list[dict[str, Any]], dict[str, Any], str]:
    """Aggregate live tool schemas, tool maps, and system prompt snippets across all registered providers."""
    if not username:
        return [], {}, ""
    all_tools: list[dict[str, Any]] = []
    all_tool_map: dict[str, Any] = {}
    prompt_parts: list[str] = []
    for impl in _CONNECTOR_PROVIDERS.values():
        try:
            tools, tmap, prompt = impl.get_tools(username)
            if tools:
                all_tools.extend(tools)
                all_tool_map.update(tmap)
            if prompt:
                prompt_parts.append(prompt)
        except Exception:
            logger.debug("Connector %s tool discovery skipped for %s", impl.provider, username, exc_info=True)
    return all_tools, all_tool_map, "\n\n".join(prompt_parts)


def call_registered_connector_tool(
    *,
    server_name: str,
    tool_name: str,
    arguments: dict[str, Any],
    current_user: str,
) -> dict[str, Any]:
    """Dispatch a `connector_*` tool call to whichever registered ConnectorProvider owns `server_name`."""
    for impl in _CONNECTOR_PROVIDERS.values():
        if impl.server_name == server_name:
            return impl.call_tool(
                tool_name=tool_name,
                arguments=arguments,
                current_user=current_user,
            )
    return {"ok": False, "is_error": True, "error": f"Unknown connector server: {server_name}"}


def get_all_connector_briefing_events(
    *,
    username: str | None,
    reference_date: date | None = None,
) -> list[dict[str, Any]]:
    """Aggregate live briefing items across all registered ConnectorProviders for `username`."""
    if not username:
        return []
    out: list[dict[str, Any]] = []
    for impl in _CONNECTOR_PROVIDERS.values():
        try:
            items = impl.get_briefing_items(username=username, reference_date=reference_date)
            if items:
                out.extend(items)
        except Exception:
            logger.debug("Connector %s briefing fetch skipped for %s", impl.provider, username, exc_info=True)
    return out
