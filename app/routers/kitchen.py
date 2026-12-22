"""Kitchen workspace routes: Running Lists, Pantry/Backstock & Isolated Recipe Vault."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from app.auth import UserContext, get_user_context
from app.config import get_settings
from app.routers.deps import check_target_circle, check_target_write
from app.schemas import (
    IngestResponse,
    ListCreate,
    ListItemInput,
    ListItemsBatchCreate,
    ListItemUpdate,
    ListUpdate,
    PantryItemCreate,
    PantryItemUpdate,
    RecipeAdaptRequest,
    RecipeNoteCreate,
    RecipeUrlImportRequest,
)
from app.services.kitchen_deals import (
    clear_expired_deals,
    create_deal,
    delete_deal,
    generate_deal_meal_plan,
    ingest_circular_deals,
    list_deals,
    match_deals_against_household,
)
from app.services.kitchen_lists import (
    add_list_items,
    clear_checked_items,
    create_list,
    delete_list,
    delete_list_item,
    find_or_create_list_by_name,
    list_all_lists,
    list_items_for_list,
    update_list,
    update_list_item,
)
from app.services.kitchen_pantry import (
    delete_pantry_item,
    list_pantry_items,
    update_pantry_item,
    upsert_pantry_item,
)
from app.services.kitchen_recipes import (
    adapt_recipe,
    extract_ingredients_from_document,
    import_recipe_from_url,
    list_recipes,
    save_recipe_note,
)
from app.services.search import get_document_by_id

router = APIRouter(prefix="/api", tags=["kitchen"])


@router.get("/lists")
def api_list_lists(
    include_archived: bool = False,
    user: UserContext = Depends(get_user_context),
) -> list[dict[str, Any]]:
    return list_all_lists(
        current_user=user.username,
        user_circles=user.circles,
        include_archived=include_archived,
    )


@router.post("/lists", status_code=201)
def api_create_list(
    payload: ListCreate,
    user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    checked_vis = check_target_circle(payload.visibility, user)
    return create_list(payload.model_copy(update={"visibility": checked_vis}), owner_user=user.username)


@router.patch("/lists/{list_id}")
def api_update_list(
    list_id: UUID,
    payload: ListUpdate,
    user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    if payload.visibility is not None:
        checked_vis = check_target_circle(payload.visibility, user)
        payload = payload.model_copy(update={"visibility": checked_vis})
    updated = update_list(list_id, payload, current_user=user.username, user_circles=user.circles)
    if not updated:
        raise HTTPException(status_code=404, detail="List not found")
    return updated


@router.delete("/lists/{list_id}", status_code=204)
def api_delete_list(
    list_id: UUID,
    user: UserContext = Depends(get_user_context),
) -> Response:
    if not delete_list(list_id, current_user=user.username, user_circles=user.circles):
        raise HTTPException(status_code=404, detail="List not found")
    return Response(status_code=204)


@router.get("/lists/{list_id}/items")
def api_list_items(
    list_id: UUID,
    include_checked: bool = True,
    user: UserContext = Depends(get_user_context),
) -> list[dict[str, Any]]:
    items = list_items_for_list(
        list_id,
        current_user=user.username,
        user_circles=user.circles,
        include_checked=include_checked,
    )
    if items is None:
        raise HTTPException(status_code=404, detail="List not found")
    return items


@router.post("/lists/{list_id}/items", status_code=201)
def api_add_list_items(
    list_id: UUID,
    payload: ListItemsBatchCreate,
    user: UserContext = Depends(get_user_context),
) -> list[dict[str, Any]]:
    added = add_list_items(
        list_id,
        payload.items,
        added_by=user.username,
        current_user=user.username,
        user_circles=user.circles,
    )
    if added is None:
        raise HTTPException(status_code=404, detail="List not found")
    return added


@router.post("/lists/by-name/{list_name}/items", status_code=201)
def api_add_items_by_list_name(
    list_name: str,
    payload: ListItemsBatchCreate,
    user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    lst = find_or_create_list_by_name(
        list_name,
        current_user=user.username,
        user_circles=user.circles,
    )
    added = add_list_items(
        lst["id"],
        payload.items,
        added_by=user.username,
        current_user=user.username,
        user_circles=user.circles,
    )
    return {"list": lst, "items": added or []}


@router.patch("/list-items/{item_id}")
def api_update_list_item(
    item_id: UUID,
    payload: ListItemUpdate,
    user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    updated = update_list_item(item_id, payload, current_user=user.username, user_circles=user.circles)
    if not updated:
        raise HTTPException(status_code=404, detail="List item not found")
    return updated


@router.delete("/list-items/{item_id}", status_code=204)
def api_delete_list_item(
    item_id: UUID,
    user: UserContext = Depends(get_user_context),
) -> Response:
    if not delete_list_item(item_id, current_user=user.username, user_circles=user.circles):
        raise HTTPException(status_code=404, detail="List item not found")
    return Response(status_code=204)


@router.post("/lists/{list_id}/clear-checked")
def api_clear_checked_items(
    list_id: UUID,
    user: UserContext = Depends(get_user_context),
) -> dict[str, int]:
    deleted = clear_checked_items(list_id, current_user=user.username, user_circles=user.circles)
    if deleted is None:
        raise HTTPException(status_code=404, detail="List not found")
    return {"deleted": deleted}


@router.get("/pantry")
def api_list_pantry(
    location: str | None = None,
    status: str | None = None,
    search: str | None = None,
    expiring_within_days: int | None = None,
    limit: int = Query(default=200, ge=1, le=500),
    user: UserContext = Depends(get_user_context),
) -> list[dict[str, Any]]:
    return list_pantry_items(
        current_user=user.username,
        user_circles=user.circles,
        location=location,
        status=status,
        search=search,
        expiring_within_days=expiring_within_days,
        limit=limit,
    )


@router.post("/pantry", status_code=201)
def api_upsert_pantry_item(
    payload: PantryItemCreate,
    user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    checked_vis = check_target_circle(payload.visibility, user)
    return upsert_pantry_item(
        payload.model_copy(update={"visibility": checked_vis}),
        current_user=user.username,
        user_circles=user.circles,
    )


@router.patch("/pantry/{item_id}")
def api_update_pantry_item(
    item_id: UUID,
    payload: PantryItemUpdate,
    user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    if payload.visibility is not None:
        checked_vis = check_target_circle(payload.visibility, user)
        payload = payload.model_copy(update={"visibility": checked_vis})
    updated = update_pantry_item(item_id, payload, current_user=user.username, user_circles=user.circles)
    if not updated:
        raise HTTPException(status_code=404, detail="Pantry item not found")
    return updated


@router.delete("/pantry/{item_id}", status_code=204)
def api_delete_pantry_item(
    item_id: UUID,
    user: UserContext = Depends(get_user_context),
) -> Response:
    if not delete_pantry_item(item_id, current_user=user.username, user_circles=user.circles):
        raise HTTPException(status_code=404, detail="Pantry item not found")
    return Response(status_code=204)


@router.get("/recipes")
def api_list_recipes(
    search: str | None = None,
    tag: str | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    user: UserContext = Depends(get_user_context),
) -> list[dict[str, Any]]:
    return list_recipes(
        current_user=user.username,
        user_circles=user.circles,
        search=search,
        tag=tag,
        limit=limit,
    )


@router.post("/recipes/import-url", response_model=IngestResponse)
async def api_import_recipe_url(
    payload: RecipeUrlImportRequest,
    user: UserContext = Depends(get_user_context),
) -> IngestResponse:
    checked_vis, _ = check_target_write(payload.visibility, "kitchen", user)
    try:
        return await run_in_threadpool(
            import_recipe_from_url,
            url=payload.url,
            current_user=user.username,
            title=payload.title,
            notes=payload.notes,
            apply_notes=payload.apply_notes,
            tags=payload.tags,
            visibility=checked_vis,
            user_circles=user.circles,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/recipes/note", response_model=IngestResponse)
async def api_create_recipe_note(
    payload: RecipeNoteCreate,
    user: UserContext = Depends(get_user_context),
) -> IngestResponse:
    checked_vis, _ = check_target_write(payload.visibility, "kitchen", user)
    try:
        return await run_in_threadpool(
            save_recipe_note,
            text=payload.text,
            current_user=user.username,
            title=payload.title,
            tags=payload.tags,
            visibility=checked_vis,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/recipes/{document_id}/adapt")
async def api_adapt_recipe(
    document_id: UUID,
    payload: RecipeAdaptRequest,
    user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    try:
        updated = await run_in_threadpool(
            adapt_recipe,
            document_id,
            note=payload.note,
            current_user=user.username,
            user_circles=user.circles,
            apply_to_recipe=payload.apply_to_recipe,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if not updated:
        raise HTTPException(status_code=404, detail="Recipe not found")
    return updated


@router.post("/recipes/{document_id}/to-list")
def api_recipe_to_list(
    document_id: UUID,
    list_name: str = Query(default="Groceries"),
    user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    doc = get_document_by_id(
        document_id,
        current_user=user.username,
        user_circles=user.circles,
        is_admin=user.is_admin,
    )
    if not doc:
        raise HTTPException(status_code=404, detail="Recipe not found")
    ingredients = extract_ingredients_from_document(doc)
    if not ingredients:
        raise HTTPException(status_code=422, detail="No structured ingredients found on this recipe.")
    lst = find_or_create_list_by_name(
        list_name,
        current_user=user.username,
        user_circles=user.circles,
    )
    items = [ListItemInput(name=ing[:200], source_recipe_id=document_id) for ing in ingredients[:50]]
    added = add_list_items(
        lst["id"],
        items,
        added_by=user.username,
        current_user=user.username,
        user_circles=user.circles,
    )
    return {"list": lst, "added_count": len(added or []), "items": added or []}


# ---------------------------------------------------------------------------
# Kitchen Deals, Circulars & Deal-Driven Meal Planner (Phase 4B)
# ---------------------------------------------------------------------------


class KitchenDealCreate(BaseModel):
    store: str = Field(..., min_length=1, max_length=120)
    item_name: str = Field(..., min_length=1, max_length=200)
    sale_price: str | None = Field(default=None, max_length=60)
    regular_price: str | None = Field(default=None, max_length=60)
    unit: str | None = Field(default=None, max_length=60)
    category: str = Field(default="general", max_length=32)
    notes: str | None = Field(default=None, max_length=300)
    valid_from: str | None = None
    valid_until: str | None = None
    visibility: str = "household"


class DealMealPlanRequest(BaseModel):
    num_meals: int = Field(default=4, ge=1, le=7)
    preferences: str | None = Field(default=None, max_length=400)
    store: str | None = Field(default=None, max_length=120)
    include_web_recipes: bool = True


@router.get("/kitchen/deals")
def api_list_kitchen_deals(
    store: str | None = None,
    search: str | None = None,
    include_expired: bool = False,
    user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    deals = list_deals(
        current_user=user.username,
        user_circles=user.circles,
        store=store,
        search=search,
        include_expired=include_expired,
    )
    matches = match_deals_against_household(
        deals,
        current_user=user.username,
        user_circles=user.circles,
    )
    stores = sorted({str(d["store"]) for d in deals if d.get("store")})
    return {"deals": deals, "matches": matches, "stores": stores}


@router.post("/kitchen/deals", status_code=201)
def api_create_kitchen_deal(
    payload: KitchenDealCreate,
    user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    checked_vis = check_target_circle(payload.visibility, user)
    try:
        return create_deal(
            store=payload.store,
            item_name=payload.item_name,
            sale_price=payload.sale_price,
            regular_price=payload.regular_price,
            unit=payload.unit,
            category=payload.category,
            notes=payload.notes,
            valid_from=payload.valid_from,
            valid_until=payload.valid_until,
            visibility=checked_vis,
            owner_user=user.username,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/kitchen/deals/import-circular", status_code=201)
async def api_import_circular(
    files: list[UploadFile] | None = File(default=None),
    raw_text: str | None = Form(default=None),
    store: str | None = Form(default=None),
    valid_until: str | None = Form(default=None),
    visibility: str = Form(default="household"),
    notify_matches: bool = Form(default=True),
    user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    checked_vis = check_target_circle(visibility, user)
    max_bytes = get_settings().max_upload_bytes
    upload_tuples: list[tuple[str, bytes, str]] = []
    for f in (files or [])[:6]:
        data = await f.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise HTTPException(status_code=413, detail=f"{f.filename or 'File'} exceeds upload size limit.")
        if data:
            upload_tuples.append((f.filename or "circular", data, f.content_type or "application/octet-stream"))

    try:
        return await run_in_threadpool(
            ingest_circular_deals,
            files=upload_tuples or None,
            raw_text=raw_text,
            store_override=store,
            valid_until_override=valid_until,
            visibility=checked_vis,
            current_user=user.username,
            user_circles=user.circles,
            notify_matches=notify_matches,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.delete("/kitchen/deals/{deal_id}", status_code=204)
def api_delete_kitchen_deal(
    deal_id: UUID,
    user: UserContext = Depends(get_user_context),
) -> Response:
    if not delete_deal(deal_id, current_user=user.username, user_circles=user.circles):
        raise HTTPException(status_code=404, detail="Deal not found")
    return Response(status_code=204)


@router.post("/kitchen/deals/clear-expired")
def api_clear_expired_deals(
    user: UserContext = Depends(get_user_context),
) -> dict[str, int]:
    removed = clear_expired_deals(current_user=user.username, user_circles=user.circles)
    return {"removed": removed}


@router.post("/kitchen/deals/meal-plan")
async def api_deal_meal_plan(
    payload: DealMealPlanRequest,
    user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    try:
        return await run_in_threadpool(
            generate_deal_meal_plan,
            num_meals=payload.num_meals,
            preferences=payload.preferences,
            store=payload.store,
            include_web_recipes=payload.include_web_recipes,
            current_user=user.username,
            user_circles=user.circles,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
