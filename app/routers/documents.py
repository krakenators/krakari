"""Document ingestion, library CRUD, proxied file streaming, queue activity, and Paperless webhook routes."""

from __future__ import annotations

import hashlib
import hmac
import mimetypes
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID

from botocore.exceptions import ClientError
from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, Query, Response, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse

from app.auth import UserContext, get_user_context
from app.config import get_settings
from app.db import get_conn
from app.routers.deps import (
    SAFE_INLINE_MIME_TYPES,
    check_target_write,
    iter_s3_body,
    parse_entities_form,
    safe_disposition_filename,
    scope_for_user,
    validate_optional_form_http_url,
)
from app.schemas import DocumentRefineRequest, DocumentUpdate, IngestResponse, NoteIngestRequest, PaperlessWebhookRequest
from app.services.entities import resolve_entity_name
from app.services.household import normalize_circle, normalize_domain
from app.services.ingest import (
    clear_document_supersede,
    derive_entities_for_document,
    get_queue_activity,
    get_queue_status,
    ingest_file_from_path,
    ingest_note,
    ingest_paperless_document,
    refine_document,
    retry_failed_document,
    supersede_document,
)
from app.services.records import delete_document, update_document
from app.services.search import get_document_by_id
from app.storage import get_storage, get_storage_for_bucket

core_router = APIRouter(tags=["documents"])
api_router = APIRouter(prefix="/api", tags=["documents"])


@core_router.post("/ingest/note", response_model=IngestResponse)
def post_ingest_note(
    payload: NoteIngestRequest,
    user: UserContext = Depends(get_user_context),
) -> IngestResponse:
    checked_vis, checked_domain = check_target_write(payload.visibility, payload.domain, user)
    effective_ingested_by = (payload.ingested_by or user.username) if user.is_admin else user.username
    effective_owner = (payload.owner_user or effective_ingested_by) if user.is_admin else user.username
    payload = payload.model_copy(
        update={
            "visibility": checked_vis,
            "domain": checked_domain,
            "ingested_by": effective_ingested_by,
            "owner_user": effective_owner,
        }
    )
    return ingest_note(payload, user_circles=user.circles)


@core_router.post("/ingest/file", response_model=IngestResponse)
async def post_ingest_file(
    file: UploadFile = File(...),
    ingested_by: str | None = Form(default=None),
    title: str | None = Form(default=None),
    caption: str | None = Form(default=None),
    category: str | None = Form(default=None),
    entities: str | None = Form(default=None),
    doc_date: datetime | None = Form(default=None),
    visibility: str = Form(default="household"),
    domain: str = Form(default="household"),
    external_source: str | None = Form(default=None),
    external_id: str | None = Form(default=None),
    external_url: str | None = Form(default=None),
    parent_document_id: UUID | None = Form(default=None),
    priority: int = Form(default=1),
    user: UserContext = Depends(get_user_context),
) -> IngestResponse:
    checked_vis, checked_domain = check_target_write(visibility, domain, user)
    safe_external_url = validate_optional_form_http_url(external_url)
    effective_owner = (ingested_by or user.username) if user.is_admin else user.username
    max_bytes = get_settings().max_upload_bytes
    filename = file.filename or "upload.txt"
    suffix = Path(filename).suffix or ".bin"
    hasher = hashlib.sha256()
    size_bytes = 0

    with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
        tmp_path = Path(tmp.name)
        while True:
            chunk = await file.read(1024 * 1024)
            if not chunk:
                break
            size_bytes += len(chunk)
            if size_bytes > max_bytes:
                tmp.close()
                tmp_path.unlink(missing_ok=True)
                raise HTTPException(
                    status_code=413,
                    detail=f"Uploaded file exceeds maximum allowed size ({max_bytes // (1024 * 1024)} MiB).",
                )
            tmp.write(chunk)
            hasher.update(chunk)

    if size_bytes == 0:
        tmp_path.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail="Uploaded file is empty")

    try:
        return await run_in_threadpool(
            ingest_file_from_path,
            file_path=tmp_path,
            filename=filename,
            content_type=file.content_type,
            content_hash=hasher.hexdigest(),
            size_bytes=size_bytes,
            ingested_by=effective_owner,
            owner_user=effective_owner,
            title=title,
            caption=caption,
            category=category,
            entities=parse_entities_form(entities),
            doc_date=doc_date,
            visibility=checked_vis,
            domain=checked_domain,
            external_source=external_source,
            external_id=external_id,
            external_url=safe_external_url,
            parent_document_id=parent_document_id,
            priority=priority,
            user_circles=user.circles,
        )
    except ValueError as exc:
        tmp_path.unlink(missing_ok=True)
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


@core_router.get("/documents")
def get_documents(
    limit: int = Query(default=25, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    category: str | None = None,
    person: str | None = None,
    entity: str | None = None,
    search: str | None = None,
    visibility: str | None = None,
    domain: str = Query(default="household"),
    include_superseded: bool = Query(default=False),
    user: UserContext = Depends(get_user_context),
) -> list[dict[str, Any]]:
    resolved_entity = resolve_entity_name(entity or person)
    search_pattern = f"%{search.strip()}%" if search and search.strip() else None
    vis_filter = normalize_circle(visibility, "") if visibility and visibility != "all" else None
    domain_filter = None if domain in ("", "all") else normalize_domain(domain, "household")
    scope = scope_for_user(user)
    allowed_circles = scope.shared_circles_for_domain(domain_filter)
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT id, source_type, title, summary, category, people, entities, tags,
                   doc_date, ingested_at, ingested_by, s3_key, mime_type, status,
                   progress_stage, progress_detail, visibility,
                   COALESCE(domain, 'household') AS domain,
                   owner_user, external_source, external_id, external_url,
                   parent_document_id, supersedes_document_id,
                   EXISTS (
                       SELECT 1 FROM documents sup
                       WHERE sup.supersedes_document_id = documents.id
                         AND sup.status = 'processed'
                         AND COALESCE(sup.domain, 'household') = COALESCE(documents.domain, 'household')
                         AND (
                             sup.visibility = ANY(%s::text[])
                             OR lower(COALESCE(sup.owner_user, sup.ingested_by, '')) = lower(%s)
                         )
                   ) AS is_superseded
            FROM documents
            WHERE (
                  visibility = ANY(%s::text[])
                  OR lower(COALESCE(owner_user, ingested_by, '')) = lower(%s)
              )
              AND (%s::text IS NULL OR COALESCE(domain, 'household') = %s)
              AND (
                  %s::boolean
                  OR NOT EXISTS (
                      SELECT 1 FROM documents sup
                      WHERE sup.supersedes_document_id = documents.id
                        AND sup.status = 'processed'
                        AND COALESCE(sup.domain, 'household') = COALESCE(documents.domain, 'household')
                        AND (
                            sup.visibility = ANY(%s::text[])
                            OR lower(COALESCE(sup.owner_user, sup.ingested_by, '')) = lower(%s)
                        )
                  )
              )
              AND (%s::text IS NULL OR visibility = %s)
              AND (%s::text IS NULL OR lower(category) = lower(%s))
              AND (
                  %s::text IS NULL
                  OR EXISTS (SELECT 1 FROM unnest(people) AS p WHERE lower(p) = lower(%s))
                  OR EXISTS (SELECT 1 FROM unnest(entities) AS ent WHERE lower(ent) = lower(%s))
              )
              AND (
                  %s::text IS NULL
                  OR COALESCE(title, '') ILIKE %s
                  OR COALESCE(summary, '') ILIKE %s
                  OR raw_text ILIKE %s
              )
            ORDER BY COALESCE(doc_date, ingested_at) DESC
            LIMIT %s OFFSET %s
            """,
            (
                allowed_circles,
                user.username,
                allowed_circles,
                user.username,
                domain_filter,
                domain_filter,
                include_superseded,
                allowed_circles,
                user.username,
                vis_filter,
                vis_filter,
                category,
                category,
                resolved_entity,
                resolved_entity,
                resolved_entity,
                search_pattern,
                search_pattern,
                search_pattern,
                search_pattern,
                limit,
                offset,
            ),
        ).fetchall()

    results: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        if item.get("s3_key"):
            item["file_url"] = f"/api/documents/{item['id']}/file"
        results.append(item)
    return results


@core_router.get("/documents/{document_id}")
def get_document(
    document_id: UUID,
    user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    doc = get_document_by_id(
        document_id,
        current_user=user.username,
        user_circles=user.circles,
        is_admin=user.is_admin,
    )
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")
    return doc


@api_router.post("/documents/{document_id}/supersede")
def api_supersede_document(
    document_id: UUID,
    payload: dict[str, Any],
    user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    old_id = str(payload.get("supersedes_document_id") or "").strip()
    if not old_id:
        raise HTTPException(status_code=422, detail="supersedes_document_id is required")
    try:
        old_uuid = UUID(old_id)
        res = supersede_document(
            document_id,
            old_uuid,
            current_user=user.username,
            user_circles=user.circles,
            force=bool(payload.get("force", False)),
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if not res:
        raise HTTPException(status_code=404, detail="Document not found or not accessible")
    return res


@api_router.delete("/documents/{document_id}/supersede")
def api_clear_document_supersede(
    document_id: UUID,
    user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    res = clear_document_supersede(
        document_id,
        current_user=user.username,
        user_circles=user.circles,
    )
    if not res:
        raise HTTPException(status_code=404, detail="Document not found or not accessible")
    return res


@core_router.get("/documents/{document_id}/file")
def download_document_file(
    document_id: UUID,
    download: bool = Query(default=False),
    user: UserContext = Depends(get_user_context),
) -> StreamingResponse:
    scope = scope_for_user(user)
    with get_conn() as conn:
        row = conn.execute(
            """
            SELECT id, title, s3_bucket, s3_key, mime_type, metadata,
                   visibility, COALESCE(domain, 'household') AS domain,
                   owner_user, ingested_by
            FROM documents
            WHERE id = %s::uuid
              AND (
                  visibility = ANY(%s::text[])
                  OR lower(COALESCE(owner_user, ingested_by, '')) = lower(%s)
              )
            """,
            (str(document_id), scope.allowed_circles, user.username),
        ).fetchone()

    if not row:
        raise HTTPException(status_code=404, detail="Document not found")
    if not scope.can_mutate_or_delete(row.get("owner_user"), row.get("ingested_by")):
        domain_circles = scope.shared_circles_for_domain(row.get("domain"))
        if (row.get("visibility") or "household") not in domain_circles:
            raise HTTPException(status_code=404, detail="Document not found")
    if not row["s3_bucket"] or not row["s3_key"]:
        raise HTTPException(status_code=404, detail="Document has no stored file")

    storage = get_storage() if row["s3_bucket"] != "local" else get_storage_for_bucket("local")
    if not storage.enabled:
        raise HTTPException(status_code=503, detail="Object storage is not configured")

    try:
        body, s3_content_type, content_length = storage.get_object_stream(
            row["s3_bucket"], row["s3_key"]
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Stored file not found in local storage") from exc
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code", "")
        if code in ("NoSuchKey", "404", "NotFound"):
            raise HTTPException(status_code=404, detail="Stored file not found in object storage") from exc
        raise HTTPException(status_code=502, detail="Failed to retrieve file from object storage") from exc

    meta = row["metadata"] or {}
    filename = safe_disposition_filename(
        meta.get("original_filename") or row["s3_key"].rsplit("/", 1)[-1]
    )
    media_type = (
        row["mime_type"]
        or s3_content_type
        or mimetypes.guess_type(filename)[0]
        or "application/octet-stream"
    )
    base_media_type = media_type.split(";", 1)[0].strip().lower()
    is_safe_type = base_media_type in SAFE_INLINE_MIME_TYPES
    allow_inline = (not download) and is_safe_type
    disposition = "inline" if allow_inline else "attachment"
    headers: dict[str, str] = {
        "Content-Disposition": f'{disposition}; filename="{filename}"',
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'none'; sandbox",
    }
    if content_length is not None:
        headers["Content-Length"] = str(content_length)

    return StreamingResponse(
        iter_s3_body(body),
        media_type=base_media_type if is_safe_type else "application/octet-stream",
        headers=headers,
    )


@core_router.patch("/documents/{document_id}")
def patch_document(
    document_id: UUID,
    payload: DocumentUpdate,
    user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    try:
        updated = update_document(
            document_id,
            payload,
            current_user=user.username,
            user_circles=user.circles,
            is_admin=user.is_admin,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if not updated:
        raise HTTPException(status_code=404, detail="Document not found")
    return updated


@core_router.post("/documents/{document_id}/refine", response_model=IngestResponse)
def post_refine_document(
    document_id: UUID,
    payload: DocumentRefineRequest,
    user: UserContext = Depends(get_user_context),
) -> IngestResponse:
    try:
        refined = refine_document(
            document_id,
            updated_text=payload.text,
            title=payload.title,
            doc_date=payload.doc_date,
            category=payload.category,
            entities=payload.entities,
            metadata=payload.metadata,
            current_user=user.username,
            user_circles=user.circles,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if not refined:
        raise HTTPException(status_code=404, detail="Document not found")
    return refined


@core_router.delete("/documents/{document_id}", status_code=204)
def remove_document(
    document_id: UUID,
    user: UserContext = Depends(get_user_context),
) -> Response:
    if not delete_document(
        document_id,
        current_user=user.username,
        user_circles=user.circles,
        is_admin=user.is_admin,
    ):
        raise HTTPException(status_code=404, detail="Document not found")
    return Response(status_code=204)


@api_router.get("/queue/status")
def api_queue_status(user: UserContext = Depends(get_user_context)) -> dict[str, int]:
    return get_queue_status(current_user=user.username, user_circles=user.circles)


@api_router.get("/queue/activity")
def api_queue_activity(
    recent_limit: int = Query(default=5, ge=1, le=20),
    user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    return get_queue_activity(
        current_user=user.username,
        recent_limit=recent_limit,
        user_circles=user.circles,
    )


@api_router.post("/documents/{document_id}/retry")
def api_retry_document(
    document_id: UUID,
    user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    retried = retry_failed_document(document_id, current_user=user.username, user_circles=user.circles)
    if not retried:
        raise HTTPException(status_code=404, detail="Failed document not found")
    return retried


@api_router.post("/documents/{document_id}/derive-entities")
def api_derive_document_entities(
    document_id: UUID,
    user: UserContext = Depends(get_user_context),
) -> dict[str, Any]:
    try:
        result = derive_entities_for_document(
            str(document_id),
            current_user=user.username,
            user_circles=user.circles,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    if not result:
        raise HTTPException(status_code=404, detail="Document not found")
    return result


@api_router.post("/webhooks/paperless", response_model=IngestResponse)
async def api_paperless_webhook(
    payload: PaperlessWebhookRequest,
    x_paperless_secret: str | None = Header(default=None, alias="X-Paperless-Secret"),
) -> IngestResponse:
    settings = get_settings()
    if not settings.paperless_webhook_secret:
        raise HTTPException(status_code=503, detail="Paperless webhook is disabled (PAPERLESS_WEBHOOK_SECRET not set)")
    if not x_paperless_secret or not hmac.compare_digest(x_paperless_secret, settings.paperless_webhook_secret):
        raise HTTPException(status_code=401, detail="Invalid Paperless webhook secret")
    try:
        return await run_in_threadpool(ingest_paperless_document, payload)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
