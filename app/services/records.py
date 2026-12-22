import json
import logging
from typing import Any
from uuid import UUID

from pgvector import Vector

from app.db import get_conn
from app.embeddings import EmbeddingClient
from app.schemas import DocumentUpdate, EventUpdate
from app.services.entities import resolve_entity_name
from app.services.household import (
    normalize_circle,
    normalize_domain,
    shared_circles_for_sql,
    validate_target_circle,
)
from app.services.search import get_document_by_id
from app.storage import get_storage_for_bucket

logger = logging.getLogger(__name__)


def _dedupe_names(names: list[str] | None) -> list[str]:
    if not names:
        return []
    seen: set[str] = set()
    resolved: list[str] = []
    for raw in names:
        canonical = resolve_entity_name(raw)
        if canonical and canonical.lower() not in seen:
            seen.add(canonical.lower())
            resolved.append(canonical)
    return resolved


def update_document(
    document_id: UUID | str,
    payload: DocumentUpdate,
    current_user: str | None = None,
    user_circles: list[str] | None = None,
    is_admin: bool = False,
) -> dict[str, Any] | None:
    existing = get_document_by_id(document_id, current_user=current_user, user_circles=user_circles)
    if not existing:
        return None

    updates = payload.model_dump(exclude_unset=True)
    existing_owner = (existing.get("owner_user") or existing.get("ingested_by") or "").strip().lower()
    caller = (current_user or "").strip().lower()
    is_owner_or_admin = is_admin or (bool(existing_owner) and existing_owner == caller)
    title = updates["title"].strip() if updates.get("title") else existing["title"]
    summary = updates["summary"] if "summary" in updates else existing["summary"]
    doc_date = updates["doc_date"] if "doc_date" in updates else existing["doc_date"]
    category = updates["category"] if "category" in updates else existing["category"]
    people = (
        _dedupe_names(updates["people"])
        if "people" in updates and updates["people"] is not None
        else existing["people"]
    )
    entities = (
        _dedupe_names(updates["entities"])
        if "entities" in updates and updates["entities"] is not None
        else existing.get("entities") or people
    )
    tags = (
        sorted({t.strip().lower() for t in updates["tags"] if t.strip()})
        if "tags" in updates and updates["tags"] is not None
        else existing["tags"]
    )
    metadata = (
        updates["metadata"]
        if "metadata" in updates and updates["metadata"] is not None
        else existing["metadata"]
    )
    existing_visibility = existing.get("visibility") or "household"
    if "visibility" in updates and updates["visibility"] is not None:
        requested_visibility = validate_target_circle(
            updates["visibility"], user_circles, is_admin=is_admin
        )
        if requested_visibility != existing_visibility and not is_owner_or_admin:
            raise PermissionError("Only the document owner or an admin can change visibility.")
        visibility = requested_visibility
    else:
        visibility = existing_visibility
    domain = (
        normalize_domain(updates["domain"])
        if "domain" in updates and updates["domain"] is not None
        else (existing.get("domain") or "household")
    )
    owner_user = existing.get("owner_user") or existing.get("ingested_by") or current_user

    with get_conn() as conn:
        conn.execute(
            """
            UPDATE documents
            SET title = %s,
                summary = %s,
                doc_date = %s,
                category = %s,
                people = %s,
                entities = %s,
                tags = %s,
                metadata = %s::jsonb,
                visibility = %s,
                domain = %s,
                owner_user = COALESCE(%s, owner_user)
            WHERE id = %s::uuid
            """,
            (
                title,
                summary,
                doc_date,
                category,
                people,
                entities,
                tags,
                json.dumps(metadata or {}),
                visibility,
                domain,
                owner_user,
                str(document_id),
            ),
        )
        conn.commit()

    return get_document_by_id(document_id, current_user=current_user, user_circles=user_circles)


def delete_document(
    document_id: UUID | str,
    current_user: str | None = None,
    user_circles: list[str] | None = None,
    is_admin: bool = False,
) -> bool:
    allowed_circles = shared_circles_for_sql(user_circles)
    with get_conn() as conn:
        row = conn.execute(
            """
            DELETE FROM documents
            WHERE id = %s::uuid
              AND (
                  visibility = ANY(%s::text[])
                  OR (%s::text IS NOT NULL AND lower(COALESCE(owner_user, ingested_by, '')) = lower(%s))
              )
              AND (
                  %s::boolean = true
                  OR (%s::text IS NOT NULL AND lower(COALESCE(owner_user, ingested_by, '')) = lower(%s))
              )
            RETURNING id, s3_bucket, s3_key
            """,
            (
                str(document_id),
                allowed_circles,
                current_user,
                current_user,
                is_admin,
                current_user,
                current_user,
            ),
        ).fetchone()
        conn.commit()

    if not row:
        return False

    if row.get("s3_bucket") and row.get("s3_key"):
        storage = get_storage_for_bucket(row["s3_bucket"])
        if storage.enabled:
            storage.delete_object(row["s3_bucket"], row["s3_key"])

    return True


def get_event_by_id(
    event_id: UUID | str,
    current_user: str | None = None,
    user_circles: list[str] | None = None,
    is_admin: bool = False,
) -> dict[str, Any] | None:
    allowed_circles = shared_circles_for_sql(user_circles)
    with get_conn() as conn:
        row = conn.execute(
            """
            SELECT
                e.id, e.document_id, e.event_date, e.date_precision,
                e.people, e.entities, e.category, e.title,
                e.provider_or_location, e.details, e.metadata,
                d.title AS document_title, d.s3_key,
                d.visibility AS document_visibility,
                COALESCE(d.owner_user, d.ingested_by) AS document_owner
            FROM events e
            LEFT JOIN documents d ON d.id = e.document_id
            WHERE e.id = %s::uuid
              AND (
                  (d.id IS NULL AND %s::boolean = true)
                  OR (
                      d.id IS NOT NULL
                      AND (
                          d.visibility = ANY(%s::text[])
                          OR (%s::text IS NOT NULL AND lower(COALESCE(d.owner_user, d.ingested_by, '')) = lower(%s))
                      )
                  )
              )
            """,
            (str(event_id), is_admin, allowed_circles, current_user, current_user),
        ).fetchone()
    return dict(row) if row else None


def update_event(
    event_id: UUID | str,
    payload: EventUpdate,
    *,
    current_user: str | None = None,
    user_circles: list[str] | None = None,
    is_admin: bool = False,
) -> dict[str, Any] | None:
    existing = get_event_by_id(
        event_id,
        current_user=current_user,
        user_circles=user_circles,
        is_admin=is_admin,
    )
    if not existing:
        return None

    updates = payload.model_dump(exclude_unset=True)
    event_date = updates.get("event_date") or existing["event_date"]
    date_precision = updates.get("date_precision") or existing["date_precision"]
    people = (
        _dedupe_names(updates["people"])
        if "people" in updates and updates["people"] is not None
        else existing["people"]
    )
    entities = (
        _dedupe_names(updates["entities"])
        if "entities" in updates and updates["entities"] is not None
        else existing.get("entities") or people
    )
    category = updates.get("category") or existing["category"]
    title = updates["title"].strip() if updates.get("title") else existing["title"]
    provider_or_location = (
        updates["provider_or_location"]
        if "provider_or_location" in updates
        else existing["provider_or_location"]
    )
    details = updates["details"] if "details" in updates else existing["details"]
    metadata = (
        updates["metadata"]
        if "metadata" in updates and updates["metadata"] is not None
        else existing.get("metadata") or {}
    )

    needs_reembed = any(
        field in updates for field in ("title", "category", "provider_or_location", "details")
    )
    vec: Vector | None = None
    embed_model: str | None = None
    if needs_reembed:
        event_text = " | ".join(
            part for part in [category, title, provider_or_location or "", details or ""] if part
        )
        try:
            embedder = EmbeddingClient()
            vec = Vector(embedder.embed_documents([event_text])[0])
            embed_model = embedder.model
        except Exception:
            logger.warning("Re-embedding event %s failed; preserving existing vector", event_id, exc_info=True)

    with get_conn() as conn:
        conn.execute(
            """
            UPDATE events
            SET event_date = %s,
                date_precision = %s,
                people = %s,
                entities = %s,
                category = %s,
                title = %s,
                provider_or_location = %s,
                details = %s,
                metadata = %s::jsonb,
                embedding = COALESCE(%s, embedding),
                embedding_model = COALESCE(%s, embedding_model)
            WHERE id = %s::uuid
            """,
            (
                event_date,
                date_precision,
                people,
                entities,
                category,
                title,
                provider_or_location,
                details,
                json.dumps(metadata),
                vec,
                embed_model,
                str(event_id),
            ),
        )
        conn.commit()

    return get_event_by_id(
        event_id,
        current_user=current_user,
        user_circles=user_circles,
        is_admin=is_admin,
    )


def delete_event(
    event_id: UUID | str,
    *,
    current_user: str | None = None,
    user_circles: list[str] | None = None,
    is_admin: bool = False,
) -> bool:
    allowed_circles = shared_circles_for_sql(user_circles)
    with get_conn() as conn:
        row = conn.execute(
            """
            DELETE FROM events e
            WHERE e.id = %s::uuid
              AND (
                  (e.document_id IS NULL AND %s::boolean = true)
                  OR EXISTS (
                      SELECT 1
                      FROM documents d
                      WHERE d.id = e.document_id
                        AND (
                            d.visibility = ANY(%s::text[])
                            OR (%s::text IS NOT NULL AND lower(COALESCE(d.owner_user, d.ingested_by, '')) = lower(%s))
                        )
                        AND (
                            %s::boolean = true
                            OR (%s::text IS NOT NULL AND lower(COALESCE(d.owner_user, d.ingested_by, '')) = lower(%s))
                        )
                  )
              )
            RETURNING e.id
            """,
            (
                str(event_id),
                is_admin,
                allowed_circles,
                current_user,
                current_user,
                is_admin,
                current_user,
                current_user,
            ),
        ).fetchone()
        conn.commit()
    return row is not None
