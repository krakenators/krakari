"""Centralized user identity & household circle resolution across all 3 auth modes.

- `AUTH_MODE=dev_insecure` (default when `AUTH_REQUIRE_PROXY_HEADER=false`):
  LAN profile switcher via `X-Family-User` (never trusts spoofed `Remote-Groups`).
- `AUTH_MODE=proxy` (or legacy `AUTH_REQUIRE_PROXY_HEADER=true`):
  Trusts ONLY the reverse-proxy header (default `Remote-User` / `Remote-Groups`)
  and optionally enforces `AUTH_TRUSTED_PROXIES` CIDR allowlist.
- `AUTH_MODE=builtin`:
  Zero-proxy self-hosted auth using HttpOnly DB-backed session cookies (`fb_session`)
  and memory-hard `scrypt` passwords + First-Run Setup Wizard.
"""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass

from fastapi import Cookie, Header, HTTPException, Request

from app.config import get_settings
from app.services.auth_sessions import SESSION_COOKIE_NAME, resolve_session_username
from app.services.cloudflare_access import (
    CloudflareAccessError,
    parse_csv_set,
    resolve_cloudflare_username,
    verify_cloudflare_access_jwt,
)
from app.services.household import (
    MemberDeactivatedError,
    list_active_profile_names,
    parse_remote_groups,
    resolve_user_circles,
)


@dataclass(frozen=True)
class UserContext:
    username: str
    circles: list[str]
    is_admin: bool = False
    auth_mode: str = "local"


def is_trusted_proxy_ip(client_host: str | None, trusted_cidrs_csv: str) -> bool:
    """Return True when `trusted_cidrs_csv` is empty OR `client_host` matches a configured CIDR."""
    raw = (trusted_cidrs_csv or "").strip()
    if not raw:
        return True
    if not client_host:
        return False
    try:
        ip = ipaddress.ip_address(client_host.strip())
    except ValueError:
        return False
    for part in raw.split(","):
        cidr = part.strip()
        if not cidr:
            continue
        try:
            net = ipaddress.ip_network(cidr, strict=False)
            if ip in net:
                return True
        except ValueError:
            continue
    return False


def normalize_user(raw_user: str | None) -> str:
    settings = get_settings()
    candidate = (raw_user or "").strip()
    if not candidate:
        return settings.default_user

    lowered = candidate.lower()
    profiles = list_active_profile_names()
    for profile in profiles:
        if profile.lower() == lowered:
            return profile
    for profile in settings.profiles:
        if profile.lower() == lowered:
            return profile
    return candidate


def _resolve_cloudflare_context(cf_jwt: str) -> UserContext:
    settings = get_settings()
    try:
        claims = verify_cloudflare_access_jwt(
            cf_jwt,
            team_domain=settings.cf_access_team_domain,
            allowed_auds=parse_csv_set(settings.cf_access_aud),
        )
        raw_user = resolve_cloudflare_username(claims, settings.cf_access_email_map)
    except CloudflareAccessError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc

    username = normalize_user(raw_user)
    try:
        circles, is_admin = resolve_user_circles(username, proxy_groups=None)
    except MemberDeactivatedError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    return UserContext(
        username=username,
        circles=circles,
        is_admin=is_admin,
        auth_mode="cloudflare",
    )


def get_user_context(
    request: Request = None,  # type: ignore[assignment]
    remote_user: str | None = Header(default=None, alias="Remote-User"),
    remote_groups: str | None = Header(default=None, alias="Remote-Groups"),
    cf_access_jwt: str | None = Header(default=None, alias="Cf-Access-Jwt-Assertion"),
    cf_authorization: str | None = Cookie(default=None, alias="CF_Authorization"),
    x_family_user: str | None = Header(default=None, alias="X-Family-User"),
    fb_session: str | None = Cookie(default=None, alias=SESSION_COOKIE_NAME),
) -> UserContext:
    settings = get_settings()
    mode = settings.effective_auth_mode
    raw_cf_hdr = cf_access_jwt if isinstance(cf_access_jwt, str) else ""
    raw_cf_cookie = cf_authorization if isinstance(cf_authorization, str) else ""
    cf_token = (raw_cf_hdr or raw_cf_cookie).strip()

    if mode == "cloudflare":
        if not cf_token:
            raise HTTPException(
                status_code=401,
                detail="Authentication required (missing Cf-Access-Jwt-Assertion header).",
            )
        return _resolve_cloudflare_context(cf_token)

    # Dual-path support: when Cloudflare Access is configured alongside proxy/dev_insecure,
    # cryptographically verify any presented Cloudflare JWT (fail-closed if invalid).
    if cf_token and settings.cloudflare_access_configured:
        return _resolve_cloudflare_context(cf_token)

    if mode == "proxy":
        if request is not None and settings.auth_trusted_proxies.strip():
            client_host = request.client.host if request.client else None
            if not is_trusted_proxy_ip(client_host, settings.auth_trusted_proxies):
                raise HTTPException(
                    status_code=403,
                    detail="Proxy auth headers rejected from untrusted peer address.",
                )
        user_header_name = settings.auth_proxy_user_header.strip() or "Remote-User"
        groups_header_name = settings.auth_proxy_groups_header.strip() or "Remote-Groups"
        raw_proxy_user = (
            request.headers.get(user_header_name)
            if (request is not None and user_header_name.lower() != "remote-user")
            else remote_user
        )
        raw_proxy_groups = (
            request.headers.get(groups_header_name)
            if (request is not None and groups_header_name.lower() != "remote-groups")
            else remote_groups
        )
        proxy_user = (raw_proxy_user or "").strip()
        if not proxy_user:
            raise HTTPException(
                status_code=401,
                detail=f"Authentication required (missing trusted {user_header_name} header).",
            )
        username = normalize_user(proxy_user)
        proxy_group_list = parse_remote_groups(raw_proxy_groups)
        try:
            circles, is_admin = resolve_user_circles(username, proxy_groups=proxy_group_list)
        except MemberDeactivatedError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        return UserContext(
            username=username,
            circles=circles,
            is_admin=is_admin,
            auth_mode="proxy",
        )

    if mode == "builtin":
        session_user = resolve_session_username(fb_session)
        if not session_user:
            raise HTTPException(status_code=401, detail="Sign in required.")
        username = normalize_user(session_user)
        try:
            circles, is_admin = resolve_user_circles(username, proxy_groups=None)
        except MemberDeactivatedError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        return UserContext(
            username=username,
            circles=circles,
            is_admin=is_admin,
            auth_mode="builtin",
        )

    # Local LAN / dev_insecure mode: NEVER trust Remote-Groups
    proxy_user = (remote_user or "").strip()
    username = normalize_user(proxy_user or x_family_user)
    try:
        circles, is_admin = resolve_user_circles(username, proxy_groups=None)
    except MemberDeactivatedError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    return UserContext(
        username=username,
        circles=circles,
        is_admin=is_admin,
        auth_mode="local",
    )


def get_current_user(
    request: Request = None,  # type: ignore[assignment]
    remote_user: str | None = Header(default=None, alias="Remote-User"),
    cf_access_jwt: str | None = Header(default=None, alias="Cf-Access-Jwt-Assertion"),
    cf_authorization: str | None = Cookie(default=None, alias="CF_Authorization"),
    x_family_user: str | None = Header(default=None, alias="X-Family-User"),
    fb_session: str | None = Cookie(default=None, alias=SESSION_COOKIE_NAME),
) -> str:
    return get_user_context(
        request=request,
        remote_user=remote_user,
        remote_groups=None,
        cf_access_jwt=cf_access_jwt,
        cf_authorization=cf_authorization,
        x_family_user=x_family_user,
        fb_session=fb_session,
    ).username
