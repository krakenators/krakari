"""Per-user Notification Preferences, Daily Digest, Web Push & Signed One-Tap Action routes."""

from __future__ import annotations

import html
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, Field

from app.auth import UserContext, get_user_context
from app.services.notifications import (
    delete_push_subscription,
    dispatch_to_user,
    execute_signed_action,
    get_user_preferences,
    list_recent_deliveries,
    save_push_subscription,
    send_user_digest_now,
    update_user_preferences,
)

router = APIRouter(prefix="/api/notifications", tags=["notifications"])


class NotificationPreferencesPatch(BaseModel):
    digest_enabled: bool | None = None
    digest_time: str | None = None
    timezone: str | None = None
    digest_days: list[str] | None = None
    reminders_enabled: bool | None = None
    email_enabled: bool | None = None
    email_address: str | None = None
    ntfy_enabled: bool | None = None
    ntfy_topic: str | None = None
    webpush_enabled: bool | None = None
    include_calendar: bool | None = None
    include_tasks: bool | None = None
    include_pantry: bool | None = None
    include_upcoming: bool | None = None


class PushSubscriptionKeys(BaseModel):
    p256dh: str = Field(..., min_length=8, max_length=512)
    auth: str = Field(..., min_length=8, max_length=256)


class PushSubscriptionRequest(BaseModel):
    endpoint: str = Field(..., min_length=12, max_length=2048)
    keys: PushSubscriptionKeys


class PushUnsubscribeRequest(BaseModel):
    endpoint: str = Field(..., min_length=12, max_length=2048)


@router.get("/preferences")
def api_get_notification_preferences(
    user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    return get_user_preferences(user.username)


@router.patch("/preferences")
def api_update_notification_preferences(
    payload: NotificationPreferencesPatch,
    user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    try:
        return update_user_preferences(user.username, payload.model_dump(exclude_unset=True))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/push/subscribe", status_code=201)
def api_subscribe_webpush(
    payload: PushSubscriptionRequest,
    request: Request,
    user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    try:
        sub = save_push_subscription(
            user.username,
            endpoint=payload.endpoint,
            p256dh=payload.keys.p256dh,
            auth=payload.keys.auth,
            user_agent=request.headers.get("user-agent"),
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"ok": True, "subscription": sub}


@router.delete("/push/subscribe")
def api_unsubscribe_webpush(
    payload: PushUnsubscribeRequest,
    user: UserContext = Depends(get_user_context),
) -> dict[str, bool]:
    removed = delete_push_subscription(user.username, payload.endpoint)
    return {"ok": True, "removed": removed}


@router.post("/test")
def api_send_test_notification(
    user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    results = dispatch_to_user(
        username=user.username,
        kind="test",
        title="Family Brain Test Notification",
        text_body=f"Hi {user.username}! Your Family Brain notifications are working.",
        html_body=(
            f"<p>Hi <strong>{html.escape(user.username)}</strong>! "
            "Your Family Brain notifications are configured and working.</p>"
        ),
        priority=3,
        tags=["white_check_mark", "house"],
    )
    if not results:
        raise HTTPException(
            status_code=400,
            detail="Enable at least one notification channel (Email, ntfy, or Browser Push) first.",
        )
    return {"ok": True, "results": results}


@router.post("/digest/send-now")
def api_send_digest_now(
    user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    res = send_user_digest_now(user.username, user_circles=user.circles)
    if not res.get("results"):
        raise HTTPException(
            status_code=400,
            detail="Enable at least one notification channel (Email, ntfy, or Browser Push) first.",
        )
    return {"ok": True, **res}


@router.get("/deliveries")
def api_list_notification_deliveries(
    limit: int = Query(default=15, ge=1, le=50),
    user: UserContext = Depends(get_user_context),
) -> list[dict[str, Any]]:
    return list_recent_deliveries(user.username, limit=limit)


def _render_action_response(request: Request, result: dict[str, Any], status_code: int = 200) -> Any:
    accept = (request.headers.get("accept") or "").lower()
    if "application/json" in accept and "text/html" not in accept:
        return JSONResponse(status_code=status_code, content=result)
    msg = html.escape(str(result.get("message") or result.get("detail") or "Done"))
    ok = bool(result.get("ok"))
    badge = "✓ Updated" if ok else "✕ Link Expired or Invalid"
    color = "#047857" if ok else "#b91c1c"
    return HTMLResponse(
        status_code=status_code,
        content=(
            "<!doctype html><html><head><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width,initial-scale=1'>"
            "<title>Family Brain</title></head>"
            "<body style='font-family:-apple-system,BlinkMacSystemFont,Segoe UI,sans-serif;"
            "background:#faf8f5;color:#1c1917;display:flex;align-items:center;justify-content:center;"
            "min-height:100vh;margin:0;padding:24px'>"
            "<div style='background:#fff;border:1px solid #e7e5e4;border-radius:20px;padding:28px 32px;"
            "max-width:420px;text-align:center;box-shadow:0 8px 24px rgba(0,0,0,0.06)'>"
            f"<div style='font-weight:700;font-size:15px;color:{color};margin-bottom:8px'>{badge}</div>"
            f"<p style='margin:0 0 18px;font-size:16px'>{msg}</p>"
            "<a href='/' style='display:inline-block;padding:10px 18px;border-radius:999px;"
            "background:#1c1917;color:#fff;text-decoration:none;font-size:14px;font-weight:600'>"
            "Open Family Brain</a></div></body></html>"
        ),
    )


@router.get("/action")
def api_notification_action_get(
    request: Request,
    token: str = Query(..., min_length=16),
) -> Any:
    try:
        res = execute_signed_action(token)
        return _render_action_response(request, res, status_code=200)
    except ValueError as exc:
        return _render_action_response(request, {"ok": False, "detail": str(exc)}, status_code=400)
    except LookupError as exc:
        return _render_action_response(request, {"ok": False, "detail": str(exc)}, status_code=404)


@router.post("/action")
def api_notification_action_post(
    request: Request,
    token: str = Query(..., min_length=16),
) -> Any:
    try:
        res = execute_signed_action(token)
        return _render_action_response(request, res, status_code=200)
    except ValueError as exc:
        return _render_action_response(request, {"ok": False, "detail": str(exc)}, status_code=400)
    except LookupError as exc:
        return _render_action_response(request, {"ok": False, "detail": str(exc)}, status_code=404)
