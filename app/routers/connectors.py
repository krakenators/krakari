"""Zero-Friction 1-Click OAuth 2.0 Connector routes (Phase 2E)."""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import RedirectResponse

from pydantic import BaseModel

from app.auth import UserContext, get_user_context
from app.services.connectors import (
    build_authorize_url,
    complete_oauth_callback,
    disconnect_connector,
    disconnect_connector_by_id,
    list_all_connectors_admin,
    list_shared_connectors_for_user,
    list_user_connectors,
    test_connector,
    test_connector_by_id,
    update_connector_config,
    update_connector_config_by_id,
)
from app.services.gmail_sync import (
    approve_gmail_suggestion,
    dismiss_all_pending_gmail_suggestions,
    dismiss_gmail_suggestion,
    list_pending_gmail_suggestions,
    sync_gmail_for_connector,
    sync_gmail_for_user,
)
from app.services.google_connector import lookup_gmail_for_user, read_gmail_message_for_user

router = APIRouter(prefix="/api/connectors", tags=["connectors"])
admin_router = APIRouter(prefix="/api/admin/connectors", tags=["admin-connectors"])


class ConnectorConfigPatch(BaseModel):
    sync_enabled: bool | None = None
    sync_mode: str | None = None
    gmail_label: str | None = None
    gmail_query: str | None = None
    default_visibility: str | None = None
    sync_attachments: bool | None = None
    drop_promotions: bool | None = None
    max_daily_ingests: int | None = None
    poll_interval_minutes: int | None = None


class AdminConnectorConfigPatch(ConnectorConfigPatch):
    scope: str | None = None
    label: str | None = None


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


@router.get("/shared")
def api_list_shared_connectors(
    user: UserContext = Depends(get_user_context),
) -> list[dict[str, Any]]:
    return list_shared_connectors_for_user(user.username, user_circles=user.circles)


@router.get("/google/emails/lookup")
def api_lookup_google_email(
    response: Response,
    q: str = Query(..., min_length=1, max_length=200),
    fallback_q: str | None = Query(default=None, max_length=200),
    account: str | None = Query(default=None, max_length=160),
    max_results: int = Query(default=5, ge=1, le=8),
    user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    return lookup_gmail_for_user(
        user.username,
        query=q,
        fallback_query=fallback_q,
        account=account,
        max_results=max_results,
        user_circles=user.circles,
    )


@router.get("/google/emails/{message_id}")
def api_read_google_email(
    message_id: str,
    response: Response,
    account: str | None = Query(default=None, max_length=160),
    user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    res = read_gmail_message_for_user(
        user.username,
        message_id=message_id,
        account=account,
        user_circles=user.circles,
    )
    if not res.get("ok"):
        raise HTTPException(status_code=404, detail=res.get("error") or "Email not found.")
    return res


@router.get("/google/suggestions")
def api_list_google_suggestions(
    limit: int = Query(default=25, ge=1, le=50),
    user: UserContext = Depends(get_user_context),
) -> list[dict[str, Any]]:
    return list_pending_gmail_suggestions(user.username, user_circles=user.circles, limit=limit)


@router.post("/google/suggestions/dismiss-all")
def api_dismiss_all_google_suggestions(
    user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    return dismiss_all_pending_gmail_suggestions(
        username=user.username,
        user_circles=user.circles,
    )


@router.post("/google/suggestions/{suggestion_id}/save")
def api_save_google_suggestion(
    suggestion_id: str,
    user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    try:
        return approve_gmail_suggestion(
            suggestion_id,
            username=user.username,
            user_circles=user.circles,
        )
    except ValueError as exc:
        detail = str(exc)
        status_code = 404 if "not found" in detail.lower() else 400
        raise HTTPException(status_code=status_code, detail=detail) from exc


@router.post("/google/suggestions/{suggestion_id}/dismiss")
def api_dismiss_google_suggestion(
    suggestion_id: str,
    user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    try:
        return dismiss_gmail_suggestion(
            suggestion_id,
            username=user.username,
            user_circles=user.circles,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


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
        res = complete_oauth_callback(
            username=user.username,
            provider=pid,
            code=code,
            state=state,
            is_admin=user.is_admin,
        )
    except ValueError as exc:
        return RedirectResponse(
            url=f"/settings?connector={quote(pid)}&status=error&detail={quote(str(exc)[:160])}",
            status_code=302,
        )
    dest = "/admin" if res.get("return_to") == "/admin" else "/settings"
    return RedirectResponse(url=f"{dest}?connector={quote(pid)}&status=connected", status_code=302)


@router.post("/{provider}/test")
def api_test_connector(
    provider: str,
    user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    try:
        return test_connector(user.username, provider)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.patch("/{provider}/config")
def api_update_connector_config(
    provider: str,
    payload: ConnectorConfigPatch,
    user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    try:
        updated = update_connector_config(user.username, provider, payload.model_dump(exclude_none=True))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "provider": provider.strip().lower(), "config": updated}


@router.post("/{provider}/sync")
def api_sync_connector_now(
    provider: str,
    user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    pid = provider.strip().lower()
    if pid != "google":
        raise HTTPException(status_code=404, detail=f"Manual sync is not supported for '{provider}'.")
    return sync_gmail_for_user(user.username, force=True)


@router.delete("/{provider}")
def api_disconnect_connector(
    provider: str,
    user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    removed = disconnect_connector(user.username, provider)
    return {"ok": True, "removed": removed}


# ---------------------------------------------------------------------------
# Admin-only metadata health views (NEVER returns tokens or email contents)
# ---------------------------------------------------------------------------


@admin_router.get("")
def api_admin_list_connectors(
    user: UserContext = Depends(get_user_context),
) -> list[dict[str, Any]]:
    if not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin circle required to view household connections.")
    return list_all_connectors_admin()


@admin_router.get("/shared/{provider}/connect")
def api_admin_connect_shared_provider(
    provider: str,
    request: Request,
    scope: str = Query(default="household"),
    label: str | None = Query(default=None, max_length=80),
    redirect: bool = Query(default=False),
    user: UserContext = Depends(get_user_context),
) -> Any:
    if not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin circle required to connect shared household accounts.")
    try:
        authorize_url = build_authorize_url(
            username=user.username,
            provider=provider,
            request_base_url=_request_origin(request),
            scope=scope,
            label=label,
            return_to="/admin",
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if redirect:
        return RedirectResponse(url=authorize_url, status_code=302)
    return {"ok": True, "provider": provider.lower(), "scope": scope, "authorize_url": authorize_url}


@admin_router.patch("/by-id/{connector_id}/config")
def api_admin_update_connector_config(
    connector_id: str,
    payload: AdminConnectorConfigPatch,
    user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    if not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin circle required to update shared connector settings.")
    try:
        updated = update_connector_config_by_id(connector_id, payload.model_dump(exclude_none=True))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, **updated}


@admin_router.post("/by-id/{connector_id}/sync")
def api_admin_sync_connector_now(
    connector_id: str,
    user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    if not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin circle required to trigger shared connector sync.")
    return sync_gmail_for_connector(connector_id, force=True)


@admin_router.post("/by-id/{connector_id}/test")
def api_admin_test_connector_by_id(
    connector_id: str,
    user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    if not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin circle required to test household connections.")
    try:
        return test_connector_by_id(connector_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@admin_router.delete("/by-id/{connector_id}")
def api_admin_disconnect_connector_by_id(
    connector_id: str,
    user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    if not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin circle required to disconnect household connections.")
    removed = disconnect_connector_by_id(connector_id)
    return {"ok": True, "removed": removed}


@admin_router.post("/{target_username}/{provider}/test")
def api_admin_test_connector(
    target_username: str,
    provider: str,
    user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    if not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin circle required to test member connections.")
    try:
        return test_connector(target_username, provider)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@admin_router.delete("/{target_username}/{provider}")
def api_admin_disconnect_connector(
    target_username: str,
    provider: str,
    user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    if not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin circle required to disconnect member connections.")
    removed = disconnect_connector(target_username, provider)
    return {"ok": True, "removed": removed}
