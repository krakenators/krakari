"""Shared router helpers, MIME allowlists, and AccessScope write/role guards."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from typing import Any
from urllib.parse import urlparse

from fastapi import HTTPException

from app.auth import UserContext
from app.security import AccessScope
from app.services.household import validate_target_circle

SAFE_INLINE_MIME_TYPES: frozenset[str] = frozenset(
    {
        "application/pdf",
        "image/jpeg",
        "image/png",
        "image/webp",
        "image/gif",
        "text/plain",
    }
)


def scope_for_user(user: UserContext) -> AccessScope:
    return AccessScope.from_user(user.username, user.circles, is_admin=user.is_admin)


def require_parent_or_admin(user: UserContext, action: str = "modify household directory") -> None:
    if user.is_admin or "parents" in user.circles:
        return
    raise HTTPException(
        status_code=403,
        detail=f"Parents or admin circle required to {action}.",
    )


def check_target_circle(circle: str | None, user: UserContext) -> str:
    try:
        return validate_target_circle(circle, user.circles, is_admin=user.is_admin)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


def check_target_write(
    visibility: str | None,
    domain: str | None,
    user: UserContext,
) -> tuple[str, str]:
    """Enforce both target circle membership AND household `domain_policies`."""
    try:
        return scope_for_user(user).validate_write(visibility=visibility, domain=domain)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


def validate_optional_form_http_url(raw_url: str | None) -> str | None:
    if raw_url is None:
        return None
    cleaned = raw_url.strip()
    if not cleaned:
        return None
    parsed = urlparse(cleaned)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        raise HTTPException(status_code=422, detail="external_url must use http:// or https://")
    return cleaned


def parse_entities_form(raw: str | None) -> list[str] | None:
    if not raw or not raw.strip():
        return None
    cleaned = raw.strip()
    if cleaned.startswith("["):
        try:
            parsed = json.loads(cleaned)
            if isinstance(parsed, list):
                return [str(x).strip() for x in parsed if str(x).strip()]
        except json.JSONDecodeError:
            pass
    return [part.strip() for part in cleaned.split(",") if part.strip()]


def safe_disposition_filename(name: str) -> str:
    cleaned = re.sub(r'["\\\r\n]+', "_", name).strip()
    return cleaned or "download.bin"


def iter_s3_body(body: Any, chunk_size: int = 65536) -> Iterator[bytes]:
    try:
        yield from body.iter_chunks(chunk_size=chunk_size)
    finally:
        body.close()
