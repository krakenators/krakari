"""Built-in self-hosted authentication & First-Run Setup Wizard routes (`/api/auth/*`)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Cookie, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from app.auth import UserContext, get_user_context, normalize_user
from app.config import get_settings
from app.services.auth_sessions import (
    SESSION_COOKIE_NAME,
    authenticate_password,
    check_login_rate_limit,
    clear_login_failures,
    complete_initial_setup,
    create_session,
    delete_session,
    needs_initial_setup,
    record_login_failure,
    resolve_session_username,
    set_member_password,
)

router = APIRouter(prefix="/api/auth", tags=["auth"])


class SetupRequest(BaseModel):
    username: str = Field(..., min_length=2, max_length=32)
    display_name: str = Field(..., min_length=1, max_length=80)
    password: str = Field(..., min_length=8, max_length=128)


class LoginRequest(BaseModel):
    username: str = Field(..., min_length=1, max_length=80)
    password: str = Field(..., min_length=1, max_length=128)


class PasswordUpdateRequest(BaseModel):
    username: str | None = None
    password: str = Field(..., min_length=8, max_length=128)


def _set_session_cookie(response: Response, request: Request, token: str) -> None:
    settings = get_settings()
    forwarded_proto = (request.headers.get("x-forwarded-proto") or "").lower()
    is_https = request.url.scheme == "https" or forwarded_proto == "https"
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        httponly=True,
        samesite="lax",
        secure=is_https,
        max_age=max(1, int(settings.auth_session_ttl_days)) * 86400,
        path="/",
    )


@router.get("/status")
def api_auth_status(
    fb_session: str | None = Cookie(default=None, alias=SESSION_COOKIE_NAME),
) -> dict[str, Any]:
    settings = get_settings()
    mode = settings.effective_auth_mode
    ui_mode = "local" if mode == "dev_insecure" else mode
    setup_needed = (mode == "builtin") and needs_initial_setup()
    session_user = resolve_session_username(fb_session) if mode == "builtin" else None
    return {
        "auth_mode": ui_mode,
        "household_name": settings.household_name,
        "needs_setup": setup_needed,
        "authenticated": bool(session_user) if mode == "builtin" else True,
        "current_user": normalize_user(session_user) if session_user else None,
    }


@router.post("/setup", status_code=201)
def api_auth_setup(
    payload: SetupRequest,
    request: Request,
    response: Response,
) -> dict[str, Any]:
    settings = get_settings()
    if settings.effective_auth_mode != "builtin":
        raise HTTPException(status_code=400, detail="Setup wizard is only enabled when AUTH_MODE=builtin.")
    try:
        member = complete_initial_setup(
            username=payload.username,
            display_name=payload.display_name,
            password=payload.password,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    token = create_session(member["username"], user_agent=request.headers.get("user-agent"))
    _set_session_cookie(response, request, token)
    return {"authenticated": True, "user": member}


@router.post("/login")
def api_auth_login(
    payload: LoginRequest,
    request: Request,
    response: Response,
) -> dict[str, Any]:
    settings = get_settings()
    if settings.effective_auth_mode != "builtin":
        raise HTTPException(status_code=400, detail="Password login is only enabled when AUTH_MODE=builtin.")

    client_ip = request.client.host if request.client else "unknown"
    rl_key = f"{client_ip}:{payload.username.strip().lower()}"
    if not check_login_rate_limit(rl_key):
        raise HTTPException(status_code=429, detail="Too many failed login attempts. Please wait 5 minutes.")

    member = authenticate_password(payload.username, payload.password)
    if not member:
        record_login_failure(rl_key)
        raise HTTPException(status_code=401, detail="Invalid username or password.")

    clear_login_failures(rl_key)
    token = create_session(member["username"], user_agent=request.headers.get("user-agent"))
    _set_session_cookie(response, request, token)
    return {"authenticated": True, "user": member}


@router.post("/logout")
def api_auth_logout(
    response: Response,
    fb_session: str | None = Cookie(default=None, alias=SESSION_COOKIE_NAME),
) -> dict[str, bool]:
    delete_session(fb_session)
    response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
    return {"ok": True}


@router.post("/password")
def api_set_password(
    payload: PasswordUpdateRequest,
    user: UserContext = Depends(get_user_context),
) -> dict[str, bool]:
    target = (payload.username or user.username).strip()
    if target.lower() != user.username.lower() and not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin circle required to set another member's password.")
    try:
        updated = set_member_password(target, payload.password)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if not updated:
        raise HTTPException(status_code=404, detail="Household member not found.")
    return {"ok": True}
