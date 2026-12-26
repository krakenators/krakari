"""Admin API routes for BYO AI Provider & Capability-Driven Model Routing (Phase 6D)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from app.auth import UserContext, get_user_context
from app.llm_router import (
    get_llm_router,
    get_public_ai_config,
    reset_ai_config,
    save_ai_config,
)
from app.services.pii_shield import (
    get_effective_pii_config,
    reset_pii_shield_config,
    save_pii_shield_config,
)

router = APIRouter(prefix="/api/ai", tags=["ai-config"])


class AIProviderConfigUpdate(BaseModel):
    provider: str = Field(..., min_length=2, max_length=32)
    base_url: str | None = Field(default=None, max_length=300)
    api_key: str | None = Field(default=None, max_length=512)
    model: str = Field(..., min_length=1, max_length=120)
    chat_model: str | None = Field(default=None, max_length=120)
    extraction_model: str | None = Field(default=None, max_length=120)
    vision_model: str | None = Field(default=None, max_length=120)


class AIProviderTestRequest(BaseModel):
    provider: str | None = Field(default=None, max_length=32)
    base_url: str | None = Field(default=None, max_length=300)
    api_key: str | None = Field(default=None, max_length=512)
    model: str | None = Field(default=None, max_length=120)


class PIIShieldConfigUpdate(BaseModel):
    categories: dict[str, bool] = Field(default_factory=dict)
    custom_terms: list[str] = Field(default_factory=list, max_length=50)


def _require_admin(user: UserContext) -> None:
    if not user.is_admin:
        raise HTTPException(status_code=403, detail="Only household admins can modify AI provider configuration.")


@router.get("/config")
def api_get_ai_config(
    user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    return get_public_ai_config()


@router.put("/config")
def api_update_ai_config(
    payload: AIProviderConfigUpdate,
    user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    _require_admin(user)
    try:
        return save_ai_config(payload.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.delete("/config")
def api_reset_ai_config(
    user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    _require_admin(user)
    return reset_ai_config()


@router.post("/config/test")
async def api_test_ai_config(
    payload: AIProviderTestRequest | None = None,
    user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    _require_admin(user)
    candidate = payload.model_dump(exclude_none=True) if payload else None
    return await run_in_threadpool(get_llm_router().test_connection, candidate or None)


@router.get("/pii-shield")
def api_get_pii_shield_config(
    user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    _require_admin(user)
    return get_effective_pii_config()


@router.put("/pii-shield")
def api_update_pii_shield_config(
    payload: PIIShieldConfigUpdate,
    user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    _require_admin(user)
    try:
        return save_pii_shield_config(payload.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.delete("/pii-shield")
def api_reset_pii_shield_config(
    user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    _require_admin(user)
    return reset_pii_shield_config()
