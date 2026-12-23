"""Health, Config, Insights, Timeline Events, Hybrid Search & Direct RAG Ask routes."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response

from app.auth import UserContext, get_user_context
from app.config import get_settings
from app.db import get_conn
from app.mcp_client import get_mcp_manager
from app.routers.deps import scope_for_user
from app.schemas import AskRequest, AskResponse, ConfigResponse, EventUpdate, InsightsResponse, SearchRequest
from app.services.chat import run_rag_ask
from app.services.entities import resolve_entity_name
from app.services.household import get_household_config, list_active_profile_names, normalize_domain
from app.services.insights import get_insights
from app.services.records import delete_event, update_event
from app.services.search import hybrid_search, query_events
from app.storage import get_storage

core_router = APIRouter(tags=["core"])
api_router = APIRouter(prefix="/api", tags=["core"])


@core_router.get("/health/live")
def health_live() -> dict[str, Any]:
    """Lightweight liveness probe (zero DB/network calls so transient Postgres blips never CrashLoop pods)."""
    return {"status": "alive"}


@core_router.get("/health/ready")
def health_ready() -> dict[str, Any]:
    """Readiness probe verifying Postgres connectivity and configured storage."""
    settings = get_settings()
    with get_conn() as conn:
        conn.execute("SELECT 1")
    storage = get_storage()
    return {
        "status": "ready",
        "app_env": settings.app_env,
        "storage_backend": storage.backend_name,
        "storage_enabled": storage.enabled,
    }


@core_router.get("/health")
def health() -> dict[str, Any]:
    settings = get_settings()
    with get_conn() as conn:
        conn.execute("SELECT 1")
    storage = get_storage()
    return {
        "status": "ok",
        "app_env": settings.app_env,
        "embedding_model": settings.embedding_model,
        "llm_configured": bool(settings.llm_api_key),
        "llm_model": settings.llm_model if settings.llm_api_key else None,
        "s3_configured": bool(settings.s3_access_key_id and settings.s3_secret_access_key),
        "storage_backend": storage.backend_name,
    }


@core_router.get("/events")
def get_events(
    person: str | None = None,
    entity: str | None = None,
    category: str | None = None,
    domain: str = Query(default="household"),
    limit: int = Query(default=25, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    user: UserContext = Depends(get_user_context),
) -> list[dict[str, Any]]:
    resolved_entity = resolve_entity_name(entity or person)
    domain_filter = None if domain in ("", "all") else normalize_domain(domain, "household")
    allowed_circles = scope_for_user(user).shared_circles_for_domain(domain_filter)
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT e.id, e.document_id, e.event_date, e.date_precision, e.people, e.entities,
                   e.category, e.title, e.provider_or_location, e.details,
                   d.title AS document_title, d.s3_key,
                   COALESCE(d.visibility, 'household') AS visibility
            FROM events e
            LEFT JOIN documents d ON d.id = e.document_id
            WHERE (d.id IS NULL OR %s::text IS NULL OR COALESCE(d.domain, 'household') = %s)
              AND (
                  d.id IS NULL
                  OR d.visibility = ANY(%s::text[])
                  OR lower(COALESCE(d.owner_user, d.ingested_by, '')) = lower(%s)
              )
              AND (
                  %s::text IS NULL
                  OR EXISTS (SELECT 1 FROM unnest(e.people) AS p WHERE lower(p) = lower(%s))
                  OR EXISTS (SELECT 1 FROM unnest(e.entities) AS ent WHERE lower(ent) = lower(%s))
              )
              AND (%s::text IS NULL OR lower(e.category) = lower(%s))
            ORDER BY e.event_date DESC, e.created_at DESC
            LIMIT %s OFFSET %s
            """,
            (
                domain_filter,
                domain_filter,
                allowed_circles,
                user.username,
                resolved_entity,
                resolved_entity,
                resolved_entity,
                category,
                category,
                limit,
                offset,
            ),
        ).fetchall()

    results: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        if item.get("document_id") and item.get("s3_key"):
            item["file_url"] = f"/api/documents/{item['document_id']}/file"
        results.append(item)
    return results


@core_router.patch("/events/{event_id}")
def patch_event(
    event_id: UUID,
    payload: EventUpdate,
    user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    updated = update_event(
        event_id,
        payload,
        current_user=user.username,
        user_circles=user.circles,
        is_admin=user.is_admin,
    )
    if not updated:
        raise HTTPException(status_code=404, detail="Event not found")
    return updated


@core_router.delete("/events/{event_id}", status_code=204)
def remove_event(
    event_id: UUID,
    user: UserContext = Depends(get_user_context),
) -> Response:
    if not delete_event(
        event_id,
        current_user=user.username,
        user_circles=user.circles,
        is_admin=user.is_admin,
    ):
        raise HTTPException(status_code=404, detail="Event not found")
    return Response(status_code=204)


@core_router.post("/search")
def post_search(
    payload: SearchRequest,
    user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    """Direct hybrid + timeline retrieval (with automatic FTS fallback if embedder is offline)."""
    dom = payload.domain or "household"
    events = query_events(
        query=payload.query,
        person=payload.person,
        entity=payload.entity,
        category=payload.category,
        date_from=payload.date_from,
        date_to=payload.date_to,
        limit=payload.limit,
        current_user=user.username,
        user_circles=user.circles,
        domain=dom,
        is_admin=user.is_admin,
    )
    chunks = hybrid_search(
        query=payload.query,
        person=payload.person,
        entity=payload.entity,
        category=payload.category,
        date_from=payload.date_from,
        date_to=payload.date_to,
        limit=payload.limit,
        current_user=user.username,
        user_circles=user.circles,
        domain=dom,
        is_admin=user.is_admin,
    )
    return {"events": events, "chunks": chunks}


@core_router.post("/ask", response_model=AskResponse)
def post_ask(
    payload: AskRequest,
    user: UserContext = Depends(get_user_context),
) -> AskResponse:
    tuning_dict = payload.tuning.model_dump(exclude_none=True) if payload.tuning else None
    try:
        answer, sources, tool_calls_used = run_rag_ask(
            question=payload.question,
            tuning=tuning_dict,
            current_user=user.username,
            user_circles=user.circles,
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return AskResponse(
        answer=answer,
        sources=sources,
        tool_calls_used=tool_calls_used,
    )


@api_router.get("/config", response_model=ConfigResponse)
def get_config(
    user: UserContext = Depends(get_user_context),
) -> ConfigResponse:
    settings = get_settings()
    hcfg = get_household_config()
    storage = get_storage()
    ui_auth_mode = user.auth_mode if user.auth_mode in ("proxy", "builtin", "cloudflare") else "local"
    return ConfigResponse(
        app_env=settings.app_env,
        household_name=settings.household_name,
        profiles=list_active_profile_names(),
        current_user=user.username,
        current_user_circles=user.circles,
        is_admin=user.is_admin,
        available_circles=hcfg["circles"],
        domain_policies=hcfg["domain_policies"],
        auth_mode=ui_auth_mode,
        needs_setup=False,
        logout_url=settings.auth_logout_url.strip() or None,
        embedding_model=settings.embedding_model,
        llm_configured=bool(settings.llm_api_key),
        llm_model=settings.llm_model if settings.llm_api_key else None,
        s3_configured=bool(settings.s3_access_key_id and settings.s3_secret_access_key),
        storage_backend=storage.backend_name,
        features={
            "vision_ocr": bool(settings.llm_api_key),
            "tasks": True,
            "kitchen": True,
            "mcp": get_mcp_manager().has_configured_servers(),
        },
    )


@api_router.get("/insights", response_model=InsightsResponse)
def get_home_insights(user: UserContext = Depends(get_user_context)) -> dict[str, Any]:
    return get_insights(current_user=user.username, user_circles=user.circles)


@api_router.get("/digest/preview")
def get_digest_preview(user: UserContext = Depends(get_user_context)) -> dict[str, Any]:
    """Structured daily briefing preview ready for Home UI, push notifications, or morning email digest."""
    ins = get_insights(current_user=user.username, user_circles=user.circles)
    return {
        "user": user.username,
        "circles": user.circles,
        "briefing": ins.get("briefing") or {},
        "calendar_today": ins.get("calendar_today") or [],
        "open_tasks": ins.get("open_tasks") or [],
        "expiring_pantry": ins.get("expiring_pantry") or [],
        "upcoming": ins.get("upcoming") or [],
    }
