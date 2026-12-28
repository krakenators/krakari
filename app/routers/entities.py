"""Household Ontology (`entities`) and legacy `/people` compatibility routes."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response

from app.auth import UserContext, get_user_context
from app.routers.deps import require_parent_or_admin
from app.schemas import EntityCreate, EntityMergeRequest, EntityOut, EntityType, EntityUpdate, PersonCreate, PersonOut
from app.services.entities import (
    create_entity,
    delete_entity,
    get_entity_by_id,
    list_entities,
    merge_entities,
    update_entity,
    upsert_person_compat,
)
from app.services.object_links import get_entity_dossier
from app.services.search import list_people

core_router = APIRouter(tags=["people"])
api_router = APIRouter(prefix="/api/entities", tags=["entities"])


@core_router.get("/people", response_model=list[PersonOut])
def get_people(_user: UserContext = Depends(get_user_context)) -> list[dict[str, Any]]:
    return list_people()


@core_router.post("/people", response_model=PersonOut, status_code=201)
def upsert_person(
    payload: PersonCreate,
    user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    require_parent_or_admin(user, "update household people")
    return upsert_person_compat(payload)


@api_router.get("", response_model=list[EntityOut])
def api_list_entities(
    entity_type: EntityType | None = None,
    is_core: bool | None = None,
    search: str | None = None,
    domain: str = "household",
    user: UserContext = Depends(get_user_context),
) -> list[dict[str, Any]]:
    return list_entities(
        entity_type=entity_type,
        is_core=is_core,
        search=search,
        current_user=user.username,
        user_circles=user.circles,
        domain=domain,
        is_admin=user.is_admin,
    )


@api_router.post("", response_model=EntityOut, status_code=201)
def api_create_entity(
    payload: EntityCreate,
    user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    require_parent_or_admin(user, "create household entities")
    try:
        return create_entity(payload, owner_user=user.username)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@api_router.get("/{entity_id}", response_model=EntityOut)
def api_get_entity(
    entity_id: UUID,
    user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    ent = get_entity_by_id(
        entity_id,
        current_user=user.username,
        user_circles=user.circles,
        is_admin=user.is_admin,
        enforce_scope=True,
    )
    if not ent:
        raise HTTPException(status_code=404, detail="Entity not found")
    return ent


@api_router.get("/{entity_id}/dossier")
def api_get_entity_dossier(
    entity_id: UUID,
    user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    dossier = get_entity_dossier(
        entity_id,
        current_user=user.username,
        user_circles=user.circles,
    )
    if not dossier:
        raise HTTPException(status_code=404, detail="Entity not found")
    return dossier


@api_router.patch("/{entity_id}", response_model=EntityOut)
def api_update_entity(
    entity_id: UUID,
    payload: EntityUpdate,
    user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    require_parent_or_admin(user, "update household entities")
    try:
        updated = update_entity(entity_id, payload)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if not updated:
        raise HTTPException(status_code=404, detail="Entity not found")
    return updated


@api_router.delete("/{entity_id}", status_code=204)
def api_delete_entity(
    entity_id: UUID,
    user: UserContext = Depends(get_user_context),
) -> Response:
    require_parent_or_admin(user, "delete household entities")
    if not delete_entity(entity_id):
        raise HTTPException(status_code=404, detail="Entity not found")
    return Response(status_code=204)


@api_router.post("/{source_id}/merge", response_model=EntityOut)
def api_merge_entity(
    source_id: UUID,
    payload: EntityMergeRequest,
    user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    require_parent_or_admin(user, "merge household entities")
    try:
        merged = merge_entities(source_id, payload.target_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not merged:
        raise HTTPException(status_code=404, detail="Source or target entity not found")
    return merged
