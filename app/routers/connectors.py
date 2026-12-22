"""Zero-Friction 1-Click OAuth 2.0 Connector routes (Phase 2E)."""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import RedirectResponse

from app.auth import UserContext, get_user_context
from app.services.connectors import (
    build_authorize_url,
    complete_oauth_callback,
    disconnect_connector,
    list_user_connectors,
)
from app.services.google_connector import test_google_connector

router = APIRouter(prefix="/api/connectors", tags=["connectors"])


def _request_origin(request: Request) -> str:
    proto = request.headers.get("x-forwarded-proto") or request.url.scheme or "https"
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc
    return f"{proto}://{host}" if host else ""


@router.get("")
def api_list_connectors(
    request: Request,
    user: UserContext = Depends(get_user_context),
) -> list[dict[str, Any]]:
    return list_user_connectors(user.username, request_base_url=_request_origin(request))


@router.get("/{provider}/connect")
def api_connect_provider(
    provider: str,
    request: Request,
    redirect: bool = Query(default=False),
    user: UserContext = Depends(get_user_context),
) -> Any:
    try:
        authorize_url = build_authorize_url(
            username=user.username,
            provider=provider,
            request_base_url=_request_origin(request),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if redirect:
        return RedirectResponse(url=authorize_url, status_code=302)
    return {"ok": True, "provider": provider.lower(), "authorize_url": authorize_url}


@router.get("/{provider}/callback")
def api_connector_callback(
    provider: str,
    code: str | None = Query(default=None),
    state: str | None = Query(default=None),
    error: str | None = Query(default=None),
    user: UserContext = Depends(get_user_context),
) -> RedirectResponse:
    pid = provider.strip().lower()
    if error:
        return RedirectResponse(
            url=f"/settings?connector={quote(pid)}&status=error&detail={quote(error[:120])}",
            status_code=302,
        )
    if not code or not state:
        return RedirectResponse(
            url=f"/settings?connector={quote(pid)}&status=error&detail=missing_code_or_state",
            status_code=302,
        )
    try:
        complete_oauth_callback(username=user.username, provider=pid, code=code, state=state)
    except ValueError as exc:
        return RedirectResponse(
            url=f"/settings?connector={quote(pid)}&status=error&detail={quote(str(exc)[:160])}",
            status_code=302,
        )
    return RedirectResponse(url=f"/settings?connector={quote(pid)}&status=connected", status_code=302)


@router.post("/{provider}/test")
def api_test_connector(
    provider: str,
    user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    pid = provider.strip().lower()
    if pid != "google":
        raise HTTPException(status_code=404, detail=f"Unsupported connector: {provider}")
    return test_google_connector(user.username)


@router.delete("/{provider}")
def api_disconnect_connector(
    provider: str,
    user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    removed = disconnect_connector(user.username, provider)
    return {"ok": True, "removed": removed}
