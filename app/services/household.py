"""Configurable Household Circles, Members, and Domain Access Policies.

Supports multi-circle visibility ('household', 'parents', 'admins', 'private',
or any custom circle slug) so households can evolve (e.g. adding kids) or
self-host with custom member groups and domain defaults without code changes.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from typing import Any

from app.config import get_settings
from app.db import get_conn, is_pool_initialized

logger = logging.getLogger(__name__)

_CACHE_TTL_SECONDS = 30.0
_CACHE_LOCK = threading.Lock()
_MEMBERS_CACHE: tuple[float, list[dict[str, Any]]] | None = None
_SETTINGS_CACHE: tuple[float, dict[str, Any]] | None = None


def invalidate_household_cache() -> None:
    """Clear TTL-cached household members and settings immediately after mutations."""
    global _MEMBERS_CACHE, _SETTINGS_CACHE
    with _CACHE_LOCK:
        _MEMBERS_CACHE = None
        _SETTINGS_CACHE = None

CIRCLE_SLUG_RE = re.compile(r"^[a-z0-9_-]{2,32}$")

DEFAULT_CIRCLES: list[str] = ["household", "parents", "private"]

DEFAULT_DOMAIN_POLICIES: dict[str, dict[str, Any]] = {
    "household": {"default_visibility": "household", "allowed_circles": ["household"]},
    "kitchen": {"default_visibility": "household", "allowed_circles": ["household"]},
    "research": {"default_visibility": "parents", "allowed_circles": ["parents", "household"]},
    "health": {"default_visibility": "private", "allowed_circles": ["parents", "household"]},
    "finance": {"default_visibility": "parents", "allowed_circles": ["parents"]},
}


class MemberDeactivatedError(PermissionError):
    """Raised when a deactivated household member attempts to access the API."""


def normalize_circle(raw: str | None, default: str = "household") -> str:
    cleaned = (raw or "").strip().lower()
    if cleaned and CIRCLE_SLUG_RE.fullmatch(cleaned):
        return cleaned
    return default


def normalize_domain(raw: str | None, default: str = "household") -> str:
    cleaned = (raw or "").strip().lower()
    if cleaned and CIRCLE_SLUG_RE.fullmatch(cleaned):
        return cleaned
    return default


def shared_circles_for_sql(circles: list[str] | None) -> list[str]:
    """Return shared group slugs safe for `visibility = ANY(%s::text[])`.

    IMPORTANT: Never include 'private' here — private records are strictly matched
    via `owner_user = current_user`.
    """
    out: list[str] = ["household"]
    seen = {"household"}
    for raw in circles or []:
        c = (raw or "").strip().lower()
        if not c or c == "private" or not CIRCLE_SLUG_RE.fullmatch(c):
            continue
        if c not in seen:
            seen.add(c)
            out.append(c)
    return out


def validate_target_circle(
    circle: str | None,
    user_circles: list[str] | None,
    *,
    is_admin: bool = False,
) -> str:
    """Validate that the caller is permitted to write a record to the requested circle."""
    normalized = normalize_circle(circle, "household")
    if normalized in ("household", "private") or is_admin:
        return normalized
    allowed = shared_circles_for_sql(user_circles)
    if normalized not in allowed:
        raise PermissionError(f"You do not have permission to write to the '{normalized}' circle.")
    return normalized


def parse_remote_groups(raw_header: str | None) -> list[str]:
    if not raw_header:
        return []
    groups: list[str] = []
    for part in re.split(r"[,;\s]+", raw_header):
        slug = part.strip().lower()
        if slug and CIRCLE_SLUG_RE.fullmatch(slug) and slug not in groups:
            groups.append(slug)
    return groups


def resolve_user_circles(
    username: str,
    proxy_groups: list[str] | None = None,
) -> tuple[list[str], bool]:
    """Resolve effective shared circles and admin flag for a user.

    Merges DB `household_members` with optional Authelia `Remote-Groups`.
    Gracefully falls back to sane defaults if DB is unavailable (e.g. unit tests).
    """
    circles: list[str] = ["household"]
    is_admin = False

    for g in proxy_groups or []:
        slug = (g or "").strip().lower()
        if slug and slug != "private" and CIRCLE_SLUG_RE.fullmatch(slug):
            if slug not in circles:
                circles.append(slug)
            if slug == "admins":
                is_admin = True

    key = (username or "").strip().lower()
    db_found = False
    if key and is_pool_initialized():
        members = _get_db_members_cached()
        if members is not None:
            matched: dict[str, Any] | None = None
            for m in members:
                if (m.get("username") or "").strip().lower() == key:
                    matched = m
                    break
            if matched is None:
                for m in members:
                    if (m.get("display_name") or "").strip().lower() == key:
                        matched = m
                        break
            if matched:
                if not matched.get("active", True):
                    raise MemberDeactivatedError(f"Household member '{username}' is deactivated.")
                db_found = True
                is_admin = is_admin or bool(matched.get("is_admin"))
                for g in matched.get("circles") or []:
                    slug = str(g).strip().lower()
                    if slug and slug != "private" and slug not in circles:
                        circles.append(slug)

    if not db_found and not proxy_groups:
        # Backward-compatible default when household_members isn't seeded/reachable
        settings = get_settings()
        profiles = [p.lower() for p in settings.profiles]
        if key in profiles:
            if "parents" not in circles:
                circles.append("parents")
            if profiles and key == profiles[0]:
                is_admin = True
                if "admins" not in circles:
                    circles.append("admins")

    if is_admin and "admins" not in circles:
        circles.append("admins")

    return shared_circles_for_sql(circles), is_admin


def _get_db_members_cached() -> list[dict[str, Any]] | None:
    global _MEMBERS_CACHE
    if not is_pool_initialized():
        return None
    now = time.monotonic()
    with _CACHE_LOCK:
        if _MEMBERS_CACHE is not None and (now - _MEMBERS_CACHE[0]) < _CACHE_TTL_SECONDS:
            return [dict(m) for m in _MEMBERS_CACHE[1]]
    try:
        with get_conn() as conn:
            rows = conn.execute(
                """
                SELECT username, display_name, circles, is_admin, active, created_at, updated_at
                FROM household_members
                ORDER BY is_admin DESC, display_name ASC
                """
            ).fetchall()
        data = [dict(r) for r in rows]
        with _CACHE_LOCK:
            _MEMBERS_CACHE = (time.monotonic(), data)
        return [dict(m) for m in data]
    except Exception:
        return None


def _get_db_settings_cached() -> dict[str, Any] | None:
    global _SETTINGS_CACHE
    if not is_pool_initialized():
        return None
    now = time.monotonic()
    with _CACHE_LOCK:
        if _SETTINGS_CACHE is not None and (now - _SETTINGS_CACHE[0]) < _CACHE_TTL_SECONDS:
            return dict(_SETTINGS_CACHE[1])
    try:
        with get_conn() as conn:
            rows = conn.execute(
                "SELECT key, value FROM household_settings WHERE key IN ('circles', 'domain_policies')"
            ).fetchall()
        data = {str(r["key"]): r["value"] for r in rows}
        with _CACHE_LOCK:
            _SETTINGS_CACHE = (time.monotonic(), data)
        return dict(data)
    except Exception:
        return None


def list_household_members() -> list[dict[str, Any]]:
    cached = _get_db_members_cached()
    if cached is not None:
        return cached
    settings = get_settings()
    return [
        {
            "username": p.lower(),
            "display_name": p,
            "circles": ["admins", "parents", "household"] if i == 0 else ["parents", "household"],
            "is_admin": i == 0,
            "active": True,
        }
        for i, p in enumerate(settings.profiles)
    ]


def list_active_profile_names() -> list[str]:
    members = list_household_members()
    names = [m["display_name"] for m in members if m.get("active", True) and m.get("display_name")]
    if names:
        return names
    return get_settings().profiles


def get_household_config() -> dict[str, Any]:
    circles = list(DEFAULT_CIRCLES)
    domain_policies = {k: dict(v) for k, v in DEFAULT_DOMAIN_POLICIES.items()}

    raw_settings = _get_db_settings_cached()
    if raw_settings:
        raw_circles = raw_settings.get("circles")
        if isinstance(raw_circles, list):
            parsed = [normalize_circle(str(c), "") for c in raw_circles]
            parsed = [c for c in parsed if c]
            if parsed:
                circles = list(dict.fromkeys(parsed))
        raw_policies = raw_settings.get("domain_policies")
        if isinstance(raw_policies, dict):
            for dom, pol in raw_policies.items():
                if isinstance(pol, dict):
                    domain_policies[normalize_domain(dom)] = dict(pol)

    # Ensure core scopes always present
    for core in ("household", "private"):
        if core not in circles:
            circles.append(core)

    return {
        "circles": circles,
        "domain_policies": domain_policies,
        "members": list_household_members(),
    }


def upsert_household_member(
    *,
    username: str,
    display_name: str,
    circles: list[str],
    is_admin: bool = False,
    active: bool = True,
) -> dict[str, Any]:
    uname = normalize_circle(username, "")
    if not uname:
        raise ValueError("Username must be 2-32 lowercase letters, digits, hyphens, or underscores.")
    dname = display_name.strip()
    if not dname:
        raise ValueError("Display name is required.")

    clean_circles = shared_circles_for_sql(circles)
    if is_admin and "admins" not in clean_circles:
        clean_circles.append("admins")

    with get_conn() as conn:
        row = conn.execute(
            """
            INSERT INTO household_members (username, display_name, circles, is_admin, active)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (username) DO UPDATE SET
                display_name = EXCLUDED.display_name,
                circles = EXCLUDED.circles,
                is_admin = EXCLUDED.is_admin,
                active = EXCLUDED.active
            RETURNING username, display_name, circles, is_admin, active, created_at, updated_at
            """,
            (uname, dname, clean_circles, is_admin, active),
        ).fetchone()
        conn.commit()
    invalidate_household_cache()
    return dict(row)


def delete_household_member(username: str) -> bool:
    uname = (username or "").strip().lower()
    if not uname:
        return False
    with get_conn() as conn:
        row = conn.execute(
            "DELETE FROM household_members WHERE lower(username) = %s RETURNING username",
            (uname,),
        ).fetchone()
        conn.commit()
    if row is not None:
        invalidate_household_cache()
    return row is not None


def update_household_config(
    *,
    circles: list[str] | None = None,
    domain_policies: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    prev_config = get_household_config()
    with get_conn() as conn:
        removed_circles: list[str] = []
        if circles is not None:
            cleaned = list(dict.fromkeys([c for c in (normalize_circle(x, "") for x in circles) if c]))
            for req in ("household", "private"):
                if req not in cleaned:
                    cleaned.append(req)
            removed_circles = [
                c
                for c in (prev_config.get("circles") or [])
                if c not in cleaned and c not in ("household", "private")
            ]
            conn.execute(
                """
                INSERT INTO household_settings (key, value)
                VALUES ('circles', %s::jsonb)
                ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value
                """,
                (json.dumps(cleaned),),
            )
            # Clean removed circles off household_members so no stale group badges linger
            for rem in removed_circles:
                conn.execute(
                    """
                    UPDATE household_members
                    SET circles = array_remove(circles, %s)
                    WHERE %s = ANY(circles)
                    """,
                    (rem, rem),
                )
            # If caller didn't also send domain_policies, reset any policy referencing a removed circle
            if removed_circles and domain_policies is None:
                rem_set = set(removed_circles)
                existing_policies = dict(prev_config.get("domain_policies") or {})
                changed_policies = False
                for dom, pol in list(existing_policies.items()):
                    if not isinstance(pol, dict):
                        continue
                    def_vis = pol.get("default_visibility", "household")
                    allowed = list(pol.get("allowed_circles") or ["household"])
                    new_allowed = [c for c in allowed if c not in rem_set] or ["household"]
                    new_def = "household" if def_vis in rem_set else def_vis
                    if new_allowed != allowed or new_def != def_vis:
                        existing_policies[dom] = {
                            **pol,
                            "default_visibility": new_def,
                            "allowed_circles": new_allowed,
                        }
                        changed_policies = True
                if changed_policies:
                    domain_policies = existing_policies
        if domain_policies is not None:
            normalized_policies: dict[str, dict[str, Any]] = {}
            for dom, pol in domain_policies.items():
                d_key = normalize_domain(dom)
                normalized_policies[d_key] = {
                    "default_visibility": normalize_circle(pol.get("default_visibility"), "household"),
                    "allowed_circles": [
                        c for c in (normalize_circle(x, "") for x in (pol.get("allowed_circles") or ["household"])) if c
                    ]
                    or ["household"],
                }
            conn.execute(
                """
                INSERT INTO household_settings (key, value)
                VALUES ('domain_policies', %s::jsonb)
                ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value
                """,
                (json.dumps(normalized_policies),),
            )
        conn.commit()
    invalidate_household_cache()
    return get_household_config()
