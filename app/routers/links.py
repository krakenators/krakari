"""Generalized Internal Object Links API (`/api/links`)."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field

from app.auth import UserContext, get_user_context
from app.services.object_links import create_link, delete_link, get_links_for_object

router = APIRouter(prefix="/api/links", tags=["links"])


class ObjectLinkCreate(BaseModel):
    source_type: str = Field(..., min_length=2, max_length=40)
    source_id: UUID
    target_type: str = Field(..., min_length=2, max_length=40)
    target_id: UUID
    relation: str = Field(default="related_to", min_length=2, max_length=60)
    metadata: dict[str, Any] = Field(default_factory=dict)


@router.post("", status_code=201)
def api_create_link(
    payload: ObjectLinkCreate,
    _user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    try:
        return create_link(
            source_type=payload.source_type,
            source_id=payload.source_id,
            target_type=payload.target_type,
            target_id=payload.target_id,
            relation=payload.relation,
            metadata=payload.metadata,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/{object_type}/{object_id}")
def api_get_links(
    object_type: str,
    object_id: UUID,
    include_expired: bool = False,
    user: UserContext = Depends(get_user_context),
) -> list[dict[str, Any]]:
    return get_links_for_object(
        object_type,
        object_id,
        current_user=user.username,
        user_circles=user.circles,
        include_expired=include_expired,
    )


@router.delete("/{link_id}", status_code=204)
def api_delete_link(
    link_id: UUID,
    _user: UserContext = Depends(get_user_context),
) -> Response:
    if not delete_link(link_id):
        raise HTTPException(status_code=404, detail="Link not found")
    return Response(status_code=204)
