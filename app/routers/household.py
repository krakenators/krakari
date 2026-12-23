"""Household circles, domain policies, and member management routes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Response

from app.auth import UserContext, get_user_context
from app.schemas import HouseholdConfigUpdate, HouseholdMemberUpsert, HouseholdProfileUpdate
from app.services.household import (
    delete_household_member,
    get_household_config,
    get_household_profile,
    update_household_config,
    update_household_profile,
    upsert_household_member,
)

router = APIRouter(prefix="/api/household", tags=["household"])


@router.get("/config")
def api_get_household_config(user: UserContext = Depends(get_user_context)) -> dict[str, Any]:
    cfg = get_household_config()
    cfg["current_user"] = user.username
    cfg["current_user_circles"] = user.circles
    cfg["is_admin"] = user.is_admin
    return cfg


@router.patch("/config")
def api_update_household_config(
    payload: HouseholdConfigUpdate,
    user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    if not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin circle required to update household permissions.")
    return update_household_config(circles=payload.circles, domain_policies=payload.domain_policies)


@router.get("/profile")
def api_get_household_profile(user: UserContext = Depends(get_user_context)) -> dict[str, Any]:
    return get_household_profile()


@router.patch("/profile")
def api_update_household_profile(
    payload: HouseholdProfileUpdate,
    user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    if not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin circle required to update household profile settings.")
    return update_household_profile(
        household_name=payload.household_name,
        ai_instructions=payload.ai_instructions,
        default_shopping_lists=payload.default_shopping_lists,
        pantry_locations=payload.pantry_locations,
    )


@router.put("/members")
def api_upsert_household_member(
    payload: HouseholdMemberUpsert,
    user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    if not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin circle required to manage household members.")
    try:
        return upsert_household_member(
            username=payload.username,
            display_name=payload.display_name,
            circles=payload.circles,
            is_admin=payload.is_admin,
            active=payload.active,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.delete("/members/{username}", status_code=204)
def api_delete_household_member(
    username: str,
    user: UserContext = Depends(get_user_context),
) -> Response:
    if not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin circle required to manage household members.")
    if username.strip().lower() == user.username.strip().lower():
        raise HTTPException(status_code=400, detail="Cannot remove your own active member entry.")
    if not delete_household_member(username):
        raise HTTPException(status_code=404, detail="Member not found")
    return Response(status_code=204)
