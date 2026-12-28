import hashlib
import json
import logging
import tempfile
import threading
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
from pgvector import Vector

from app.chunking import chunk_text
from app.config import get_settings
from app.db import get_conn
from app.embeddings import EmbeddingClient
from app.guardrails import get_guardrail_pipeline, wrap_untrusted_context
from app.llm import LLMClient
from app.pdf_extractors import get_ocr_provider, get_pdf_extractor
from app.schemas import IngestResponse, NoteIngestRequest, PaperlessWebhookRequest
from app.services.entities import (
    list_core_entities,
    resolve_entity_name,
    resolve_known_person,
    upsert_derived_entities,
)
from app.services.household import normalize_circle, normalize_domain, shared_circles_for_sql
from app.storage import get_storage, get_storage_for_bucket

logger = logging.getLogger(__name__)

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".heic", ".heif"}
ASYNC_FILE_THRESHOLD_BYTES = 2 * 1024 * 1024  # 2 MiB -> process in background thread


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(file_path: Path) -> str:
    h = hashlib.sha256()
    with file_path.open("rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _is_image_file(filename: str, content_type: str | None) -> bool:
    lower_name = filename.lower()
    if any(lower_name.endswith(ext) for ext in IMAGE_EXTENSIONS):
        return True
    return bool(content_type and content_type.lower().startswith("image/"))


def _guess_image_mime(filename: str, content_type: str | None) -> str:
    if content_type and content_type.lower().startswith("image/"):
        return content_type.split(";")[0].strip()
    lower = filename.lower()
    if lower.endswith(".png"):
        return "image/png"
    if lower.endswith(".webp"):
        return "image/webp"
    if lower.endswith(".gif"):
        return "image/gif"
    if lower.endswith(".heic") or lower.endswith(".heif"):
        return "image/heic"
    return "image/jpeg"


ProgressCallback = Callable[[str, dict[str, Any]], None]


def update_document_progress(
    doc_id: UUID | str,
    stage: str,
    detail: dict[str, Any] | None = None,
    *,
    status: str = "processing",
) -> None:
    try:
        with get_conn() as conn:
            conn.execute(
                """
                UPDATE documents
                SET status = %s,
                    progress_stage = %s,
                    progress_detail = %s::jsonb
                WHERE id = %s::uuid
                """,
                (status, stage, json.dumps(detail or {}), str(doc_id)),
            )
            conn.commit()
    except Exception:
        logger.debug("Failed to update document progress for %s", doc_id, exc_info=True)


def enqueue_ingest_job(
    doc_id: UUID | str,
    *,
    priority: int = 10,
    job_type: str = "process_document",
    max_attempts: int = 3,
) -> UUID:
    with get_conn() as conn:
        row = conn.execute(
            """
            INSERT INTO ingest_jobs (document_id, job_type, status, priority, max_attempts)
            VALUES (%s::uuid, %s, 'queued', %s, %s)
            RETURNING id
            """,
            (str(doc_id), job_type, priority, max_attempts),
        ).fetchone()
        conn.commit()
    return row["id"]


def _extract_pdf_from_path(
    pdf_path: Path,
    filename: str,
    progress_cb: ProgressCallback | None = None,
) -> tuple[str, bool, int]:
    """Delegate PDF extraction to the configured pluggable PDFExtractor backend."""
    return get_pdf_extractor().extract_pdf(
        pdf_path,
        filename,
        progress_cb=progress_cb,
        max_ocr_pages=get_settings().max_pdf_ocr_pages,
    )


def _extract_file_from_path(
    file_path: Path,
    filename: str,
    content_type: str | None,
    progress_cb: ProgressCallback | None = None,
) -> tuple[str, bool, int | None]:
    """Return (extracted_text, used_vision_ocr, page_count)."""
    lower_name = filename.lower()
    if _is_image_file(filename, content_type):
        ocr_provider = get_ocr_provider()
        if not ocr_provider.is_available():
            raise ValueError(f"OCR backend '{ocr_provider.name}' is not configured.")
        if progress_cb:
            progress_cb("ocr", {"message": f"Reading photo with OCR ({ocr_provider.name})…"})
        mime = _guess_image_mime(filename, content_type)
        text = ocr_provider.extract_text(file_path.read_bytes(), mime, filename=filename)
        return text, True, None

    if lower_name.endswith(".pdf") or (content_type and "pdf" in content_type.lower()):
        return _extract_pdf_from_path(file_path, filename, progress_cb=progress_cb)

    # Plain text, markdown, email (.eml), csv, json
    if progress_cb:
        progress_cb("extracting", {"message": "Reading file contents…"})
    text = file_path.read_bytes().decode("utf-8", errors="replace").strip()
    return text, False, None


def _dedupe_entities(names: list[str]) -> list[str]:
    seen: set[str] = set()
    resolved: list[str] = []
    for raw in names:
        canonical = resolve_entity_name(raw)
        if canonical and canonical.lower() not in seen:
            seen.add(canonical.lower())
            resolved.append(canonical)
    return resolved


def _build_existing_response(existing: dict[str, Any], existing_events: list[dict[str, Any]]) -> IngestResponse:
    return IngestResponse(
        document_id=existing["id"],
        deduplicated=True,
        status=existing["status"],
        error_message=existing["error_message"],
        progress_stage=existing.get("progress_stage"),
        progress_detail=existing.get("progress_detail") or {},
        visibility=existing.get("visibility") or "household",
        owner_user=existing.get("owner_user"),
        external_source=existing.get("external_source"),
        external_id=existing.get("external_id"),
        external_url=existing.get("external_url"),
        parent_document_id=existing.get("parent_document_id"),
        title=existing["title"],
        summary=existing["summary"],
        category=existing["category"],
        people=existing["people"] or [],
        entities=existing["entities"] or [],
        tags=existing["tags"] or [],
        events=[dict(e) for e in existing_events],
        s3_key=existing["s3_key"],
    )


def _lookup_existing_by_external(
    external_source: str | None,
    external_id: str | None,
    *,
    current_user: str | None = None,
    user_circles: list[str] | None = None,
) -> IngestResponse | None:
    if not external_source or not external_id:
        return None
    allowed_circles = shared_circles_for_sql(user_circles)
    with get_conn() as conn:
        existing = conn.execute(
            """
            SELECT id, title, summary, category, people, entities, tags, s3_key,
                   status, error_message, progress_stage, progress_detail,
                   visibility, COALESCE(domain, 'household') AS domain,
                   owner_user, external_source, external_id,
                   external_url, parent_document_id
            FROM documents
            WHERE external_source = %s AND external_id = %s
              AND (
                  visibility = ANY(%s::text[])
                  OR (%s::text IS NOT NULL AND lower(COALESCE(owner_user, ingested_by, '')) = lower(%s))
              )
            """,
            (external_source, external_id, allowed_circles, current_user, current_user),
        ).fetchone()
        if not existing:
            return None
        existing_events = conn.execute(
            """
            SELECT id, event_date, date_precision, people, entities,
                   category, title, provider_or_location, details
            FROM events
            WHERE document_id = %s
            ORDER BY event_date DESC
            """,
            (existing["id"],),
        ).fetchall()
    return _build_existing_response(dict(existing), [dict(e) for e in existing_events])


def _lookup_existing_by_hash(
    content_hash: str,
    *,
    current_user: str | None = None,
    user_circles: list[str] | None = None,
) -> IngestResponse | None:
    allowed_circles = shared_circles_for_sql(user_circles)
    with get_conn() as conn:
        existing = conn.execute(
            """
            SELECT id, title, summary, category, people, entities, tags, s3_key,
                   status, error_message, progress_stage, progress_detail,
                   visibility, COALESCE(domain, 'household') AS domain,
                   owner_user, external_source, external_id,
                   external_url, parent_document_id
            FROM documents
            WHERE content_hash = %s
              AND (
                  visibility = ANY(%s::text[])
                  OR (%s::text IS NOT NULL AND lower(COALESCE(owner_user, ingested_by, '')) = lower(%s))
              )
            """,
            (content_hash, allowed_circles, current_user, current_user),
        ).fetchone()
        if not existing:
            return None
        existing_events = conn.execute(
            """
            SELECT id, event_date, date_precision, people, entities,
                   category, title, provider_or_location, details
            FROM events
            WHERE document_id = %s
            ORDER BY event_date DESC
            """,
            (existing["id"],),
        ).fetchall()
    return _build_existing_response(dict(existing), [dict(e) for e in existing_events])


def _resolve_dedupe_and_hash(
    *,
    content_hash: str,
    external_source: str | None,
    external_id: str | None,
    owner_user: str | None,
    visibility: str,
    user_circles: list[str] | None,
) -> tuple[IngestResponse | None, str, str | None]:
    """Deduplicate strictly within the caller's visible scope without leaking hidden docs.

    If another user already stored a private/restricted record with the same raw hash or
    external_id, we never reveal it; instead we derive an owner-scoped hash/external_id so
    the caller's own insert succeeds cleanly and still deduplicates on repeat uploads.
    """
    existing = _lookup_existing_by_external(
        external_source,
        external_id,
        current_user=owner_user,
        user_circles=user_circles,
    ) or _lookup_existing_by_hash(
        content_hash,
        current_user=owner_user,
        user_circles=user_circles,
    )
    if existing:
        return existing, content_hash, external_id

    scoped_hash = _sha256_bytes(
        f"scoped:{(owner_user or '').strip().lower()}:{visibility}:{content_hash}".encode("utf-8")
    )
    scoped_ext_id = (
        f"{external_id}#{(owner_user or '').strip().lower()}"
        if external_source and external_id and owner_user
        else external_id
    )

    # Check if caller previously stored a scoped copy of this content/external_id
    existing_scoped = _lookup_existing_by_external(
        external_source,
        scoped_ext_id,
        current_user=owner_user,
        user_circles=user_circles,
    ) or _lookup_existing_by_hash(
        scoped_hash,
        current_user=owner_user,
        user_circles=user_circles,
    )
    if existing_scoped:
        return existing_scoped, scoped_hash, scoped_ext_id

    # Check if an invisible row occupies the raw hash or (external_source, external_id)
    effective_hash = content_hash
    effective_ext_id = external_id
    with get_conn() as conn:
        hash_taken = conn.execute(
            "SELECT 1 FROM documents WHERE content_hash = %s LIMIT 1",
            (content_hash,),
        ).fetchone()
        if hash_taken:
            effective_hash = scoped_hash
        if external_source and external_id:
            ext_taken = conn.execute(
                "SELECT 1 FROM documents WHERE external_source = %s AND external_id = %s LIMIT 1",
                (external_source, external_id),
            ).fetchone()
            if ext_taken:
                effective_ext_id = scoped_ext_id

    return None, effective_hash, effective_ext_id


def _finalize_document_content(
    *,
    existing_doc_id: UUID | None,
    source_type: str,
    raw_text: str,
    content_hash: str,
    title: str | None = None,
    doc_date: datetime | None = None,
    ingested_by: str | None = None,
    category: str | None = None,
    people: list[str] | None = None,
    entities: list[str] | None = None,
    tags: list[str] | None = None,
    metadata: dict[str, Any] | None = None,
    s3_bucket: str | None = None,
    s3_key: str | None = None,
    mime_type: str | None = None,
    visibility: str = "household",
    domain: str = "household",
    owner_user: str | None = None,
    external_source: str | None = None,
    external_id: str | None = None,
    external_url: str | None = None,
    parent_document_id: UUID | None = None,
    supersedes_document_id: UUID | None = None,
    replace_children: bool = False,
    progress_cb: ProgressCallback | None = None,
) -> IngestResponse:
    settings = get_settings()
    resolved_visibility = normalize_circle(visibility, "household")
    resolved_domain = normalize_domain(domain, "household")
    resolved_owner = owner_user or ingested_by
    resolved_metadata: dict[str, Any] = dict(metadata or {})

    # Optional ingest-time prompt-injection guardrail scan (no-op when GUARDRAILS_ENABLED=false)
    guardrail_res = get_guardrail_pipeline().guard_ingest(raw_text)
    if guardrail_res.flagged:
        resolved_metadata["security_flags"] = guardrail_res.to_metadata()

    # 1. Optional LLM metadata, timeline events & derived household entities
    if progress_cb:
        progress_cb("extracting_metadata", {"message": "Extracting summary, timeline & entities…"})

    core_entities = list_core_entities()
    author_person = resolve_known_person(ingested_by or resolved_owner)
    llm = LLMClient()
    extraction_text = wrap_untrusted_context(raw_text, source_type) if guardrail_res.flagged else raw_text
    extracted = llm.extract_metadata(
        raw_text=extraction_text,
        people_roster=core_entities,
        reference_date=doc_date.date() if doc_date else None,
        author=author_person,
    )

    # Privacy & domain guardrail: never mutate shared Household Directory from
    # private/restricted circle docs or non-household domains (e.g. kitchen recipes)
    derived_entities = (
        upsert_derived_entities(
            extracted.discovered_entities,
            visibility=resolved_visibility,
            domain=resolved_domain,
            owner_user=resolved_owner,
        )
        if resolved_visibility == "household"
        and resolved_domain == "household"
        and extracted
        and extracted.discovered_entities
        else []
    )
    derived_names = [d["canonical_name"] for d in derived_entities]

    final_title = title or (extracted.title if extracted else None) or raw_text.splitlines()[0][:80]
    final_summary = extracted.summary if extracted else None
    final_category = category or (extracted.category if extracted else "general")
    final_doc_date = doc_date
    if final_doc_date is None and extracted and extracted.doc_date:
        final_doc_date = datetime(
            extracted.doc_date.year,
            extracted.doc_date.month,
            extracted.doc_date.day,
            tzinfo=timezone.utc,
        )

    merged_people = _dedupe_entities((people or []) + (extracted.people if extracted else []))
    merged_entities = _dedupe_entities(
        (entities or [])
        + merged_people
        + derived_names
        + (extracted.entities if extracted else [])
    )
    merged_tags = sorted(
        {
            t.strip().lower()
            for t in ((tags or []) + (extracted.tags if extracted else []))
            if t.strip()
        }
    )
    extracted_events = extracted.events if extracted else []

    # 2. Chunk & embed locally via Ollama in safe batches
    chunks = chunk_text(
        raw_text,
        max_chars=settings.chunk_max_chars,
        overlap_chars=settings.chunk_overlap_chars,
    )
    embedder = EmbeddingClient()
    if chunks:
        if progress_cb:
            progress_cb(
                "embedding",
                {
                    "message": f"Embedding chunks (0/{len(chunks)})…",
                    "done": 0,
                    "total": len(chunks),
                    "percent": 0,
                },
            )

        def _on_embed_batch(done: int, total: int) -> None:
            if progress_cb:
                progress_cb(
                    "embedding",
                    {
                        "message": f"Embedding chunks ({done}/{total})…",
                        "done": done,
                        "total": total,
                        "percent": int(done * 100 / max(total, 1)),
                    },
                )

        chunk_vectors = embedder.embed_documents(chunks, on_batch_done=_on_embed_batch)
    else:
        chunk_vectors = []

    event_texts = [
        " | ".join(
            part
            for part in [
                ev.category,
                ev.title,
                ev.provider_or_location or "",
                ev.details or "",
            ]
            if part
        )
        for ev in extracted_events
    ]
    event_vectors = embedder.embed_documents(event_texts) if event_texts else []

    if progress_cb:
        progress_cb("saving", {"message": "Saving indexed record…"})

    # Resolve canonical event entity names BEFORE opening the write transaction
    # so we never nest `get_conn()` pool checkouts inside `with get_conn()`.
    prepared_events: list[tuple[Any, list[float], list[str], list[str]]] = []
    for ev, vec in zip(extracted_events, event_vectors, strict=True):
        ev_people = _dedupe_entities(ev.people or merged_people)
        ev_entities = _dedupe_entities((ev.entities or merged_entities) + ev_people)
        prepared_events.append((ev, vec, ev_people, ev_entities))

    # 3. Persist document, chunks, and events atomically
    created_events: list[dict[str, Any]] = []
    with get_conn() as conn:
        if existing_doc_id is not None:
            if replace_children:
                conn.execute("DELETE FROM chunks WHERE document_id = %s::uuid", (str(existing_doc_id),))
                conn.execute("DELETE FROM events WHERE document_id = %s::uuid", (str(existing_doc_id),))
                conflict = conn.execute(
                    "SELECT id FROM documents WHERE content_hash = %s AND id <> %s::uuid",
                    (content_hash, str(existing_doc_id)),
                ).fetchone()
                safe_hash = content_hash if not conflict else _sha256_bytes(f"{existing_doc_id}:{raw_text}".encode("utf-8"))
                conn.execute(
                    """
                    UPDATE documents
                    SET title = %s,
                        raw_text = %s,
                        summary = %s,
                        content_hash = %s,
                        doc_date = %s,
                        category = %s,
                        people = %s,
                        entities = %s,
                        tags = %s,
                        metadata = metadata || %s::jsonb,
                        visibility = %s,
                        domain = %s,
                        owner_user = COALESCE(%s, owner_user),
                        status = 'processed',
                        progress_stage = 'completed',
                        progress_detail = '{}'::jsonb,
                        error_message = NULL
                    WHERE id = %s::uuid
                    """,
                    (
                        final_title,
                        raw_text,
                        final_summary,
                        safe_hash,
                        final_doc_date,
                        final_category,
                        merged_people,
                        merged_entities,
                        merged_tags,
                        json.dumps(resolved_metadata),
                        resolved_visibility,
                        resolved_domain,
                        resolved_owner,
                        str(existing_doc_id),
                    ),
                )
            else:
                conn.execute(
                    """
                    UPDATE documents
                    SET title = %s,
                        raw_text = %s,
                        summary = %s,
                        doc_date = %s,
                        category = %s,
                        people = %s,
                        entities = %s,
                        tags = %s,
                        metadata = metadata || %s::jsonb,
                        visibility = %s,
                        domain = %s,
                        owner_user = COALESCE(%s, owner_user),
                        status = 'processed',
                        progress_stage = 'completed',
                        progress_detail = '{}'::jsonb,
                        error_message = NULL
                    WHERE id = %s::uuid
                    """,
                    (
                        final_title,
                        raw_text,
                        final_summary,
                        final_doc_date,
                        final_category,
                        merged_people,
                        merged_entities,
                        merged_tags,
                        json.dumps(resolved_metadata),
                        resolved_visibility,
                        resolved_domain,
                        resolved_owner,
                        str(existing_doc_id),
                    ),
                )
            doc_id = existing_doc_id
        else:
            doc_row = conn.execute(
                """
                INSERT INTO documents (
                    source_type, title, raw_text, summary,
                    s3_bucket, s3_key, mime_type, content_hash,
                    doc_date, ingested_by, category, people, entities, tags, metadata,
                    visibility, domain, owner_user, external_source, external_id, external_url,
                    parent_document_id, supersedes_document_id,
                    status, progress_stage, progress_detail
                )
                VALUES (
                    %s, %s, %s, %s,
                    %s, %s, %s, %s,
                    %s, %s, %s, %s, %s, %s, %s::jsonb,
                    %s, %s, %s, %s, %s, %s,
                    %s, %s,
                    'processed', 'completed', '{}'::jsonb
                )
                RETURNING id
                """,
                (
                    source_type,
                    final_title,
                    raw_text,
                    final_summary,
                    s3_bucket,
                    s3_key,
                    mime_type,
                    content_hash,
                    final_doc_date,
                    ingested_by,
                    final_category,
                    merged_people,
                    merged_entities,
                    merged_tags,
                    json.dumps(resolved_metadata),
                    resolved_visibility,
                    resolved_domain,
                    resolved_owner,
                    external_source,
                    external_id,
                    external_url,
                    str(parent_document_id) if parent_document_id else None,
                    str(supersedes_document_id) if supersedes_document_id else None,
                ),
            ).fetchone()
            doc_id = doc_row["id"]

        for idx, (chunk_str, vec) in enumerate(zip(chunks, chunk_vectors, strict=True)):
            conn.execute(
                """
                INSERT INTO chunks (document_id, chunk_index, content, embedding, embedding_model)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (document_id, chunk_index) DO NOTHING
                """,
                (doc_id, idx, chunk_str, Vector(vec), embedder.model),
            )

        for ev, vec, ev_people, ev_entities in prepared_events:
            ev_row = conn.execute(
                """
                INSERT INTO events (
                    document_id, event_date, date_precision, people, entities, category,
                    title, provider_or_location, details, embedding, embedding_model
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING id, event_date, date_precision, people, entities,
                          category, title, provider_or_location, details
                """,
                (
                    doc_id,
                    ev.event_date,
                    ev.date_precision,
                    ev_people,
                    ev_entities,
                    ev.category,
                    ev.title,
                    ev.provider_or_location,
                    ev.details,
                    Vector(vec),
                    embedder.model,
                ),
            ).fetchone()
            created_events.append(dict(ev_row))

        conn.commit()

    if supersedes_document_id is not None:
        try:
            from app.services.object_links import create_link

            create_link(
                source_type="document",
                source_id=doc_id,
                target_type="document",
                target_id=supersedes_document_id,
                relation="supersedes",
                metadata={"auto_linked": True},
            )
        except Exception:
            logger.debug("Could not record supersedes object_link for %s -> %s", doc_id, supersedes_document_id, exc_info=True)

    return IngestResponse(
        document_id=doc_id,
        deduplicated=False,
        updated=replace_children,
        status="processed",
        progress_stage="completed",
        progress_detail={},
        visibility=resolved_visibility,
        domain=resolved_domain,
        owner_user=resolved_owner,
        external_source=external_source,
        external_id=external_id,
        external_url=external_url,
        parent_document_id=parent_document_id,
        title=final_title,
        summary=final_summary,
        category=final_category,
        people=merged_people,
        entities=merged_entities,
        tags=merged_tags,
        chunks_created=len(chunks),
        events_created=len(created_events),
        events=created_events,
        derived_entities=derived_entities,
        s3_key=s3_key,
    )


def _is_supersede_visibility_allowed(old_visibility: str | None, new_visibility: str | None) -> bool:
    """Prevent a narrower-scope document (e.g. private) from hiding a broader shared document."""
    old_v = (old_visibility or "household").strip().lower()
    new_v = (new_visibility or "household").strip().lower()
    if new_v == old_v:
        return True
    if new_v == "household":
        return True
    if old_v == "private" and new_v != "private":
        return True
    return False


def supersede_document(
    new_document_id: UUID | str,
    old_document_id: UUID | str,
    *,
    current_user: str | None = None,
    user_circles: list[str] | None = None,
    force: bool = False,
) -> dict[str, Any] | None:
    """Mark `new_document_id` as superseding `old_document_id` (excludes old record from default RAG)."""
    if str(new_document_id) == str(old_document_id):
        raise ValueError("A document cannot supersede itself.")
    allowed_circles = shared_circles_for_sql(user_circles)
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT id, title, status, visibility, COALESCE(domain, 'household') AS domain,
                   owner_user, ingested_by, supersedes_document_id
            FROM documents
            WHERE id IN (%s::uuid, %s::uuid)
              AND (
                  visibility = ANY(%s::text[])
                  OR (%s::text IS NOT NULL AND lower(COALESCE(owner_user, ingested_by, '')) = lower(%s))
              )
            """,
            (str(new_document_id), str(old_document_id), allowed_circles, current_user, current_user),
        ).fetchall()
        by_id = {str(r["id"]): dict(r) for r in rows}
        if str(new_document_id) not in by_id or str(old_document_id) not in by_id:
            return None

        new_doc = by_id[str(new_document_id)]
        old_doc = by_id[str(old_document_id)]

        if new_doc.get("domain") != old_doc.get("domain"):
            raise ValueError("Documents in different domains cannot supersede each other.")
        if not _is_supersede_visibility_allowed(old_doc.get("visibility"), new_doc.get("visibility")):
            raise ValueError("A narrower-visibility document cannot supersede a broader shared document.")
        if str(new_doc.get("status") or "").lower() == "failed":
            raise ValueError("A failed document cannot supersede an existing document.")

        existing_target = new_doc.get("supersedes_document_id")
        if existing_target is not None and str(existing_target) != str(old_document_id) and not force:
            raise ValueError(
                "This document already supersedes another record; pass force=true or clear the existing link first."
            )

        # Prevent superseding cycles (e.g. A -> B -> A) that would hide every record in the loop
        cursor_id = old_doc.get("supersedes_document_id")
        visited: set[str] = {str(old_document_id)}
        for _ in range(50):
            if cursor_id is None:
                break
            cur_str = str(cursor_id)
            if cur_str == str(new_document_id):
                raise ValueError("Cannot create a superseding cycle between documents.")
            if cur_str in visited:
                break
            visited.add(cur_str)
            hop = conn.execute(
                "SELECT supersedes_document_id FROM documents WHERE id = %s::uuid",
                (cur_str,),
            ).fetchone()
            cursor_id = hop["supersedes_document_id"] if hop else None

        conn.execute(
            """
            UPDATE documents
            SET supersedes_document_id = %s::uuid,
                updated_at = now()
            WHERE id = %s::uuid
            """,
            (str(old_document_id), str(new_document_id)),
        )
        conn.commit()

    try:
        from app.services.object_links import create_link

        create_link(
            source_type="document",
            source_id=new_document_id,
            target_type="document",
            target_id=old_document_id,
            relation="supersedes",
            metadata={"linked_by": current_user},
        )
    except Exception:
        logger.debug("Could not record supersedes object_link", exc_info=True)

    return {
        "ok": True,
        "document_id": str(new_document_id),
        "supersedes_document_id": str(old_document_id),
        "superseded_title": old_doc.get("title"),
        "active_now": str(new_doc.get("status") or "").lower() == "processed",
    }


def clear_document_supersede(
    document_id: UUID | str,
    *,
    current_user: str | None = None,
    user_circles: list[str] | None = None,
) -> dict[str, Any] | None:
    """Undo a document's supersede link so the previously superseded record immediately reappears."""
    allowed_circles = shared_circles_for_sql(user_circles)
    with get_conn() as conn:
        row = conn.execute(
            """
            SELECT id, supersedes_document_id
            FROM documents
            WHERE id = %s::uuid
              AND (
                  visibility = ANY(%s::text[])
                  OR (%s::text IS NOT NULL AND lower(COALESCE(owner_user, ingested_by, '')) = lower(%s))
              )
            """,
            (str(document_id), allowed_circles, current_user, current_user),
        ).fetchone()
        if not row:
            return None
        prev_target = row["supersedes_document_id"]
        conn.execute(
            """
            UPDATE documents
            SET supersedes_document_id = NULL,
                updated_at = now()
            WHERE id = %s::uuid
            """,
            (str(document_id),),
        )
        conn.execute(
            """
            DELETE FROM object_links
            WHERE source_type = 'document'
              AND source_id = %s::uuid
              AND relation = 'supersedes'
            """,
            (str(document_id),),
        )
        conn.commit()

    return {
        "ok": True,
        "document_id": str(document_id),
        "cleared_supersedes_document_id": str(prev_target) if prev_target is not None else None,
    }


def refine_document(
    document_id: UUID | str,
    *,
    updated_text: str,
    title: str | None = None,
    doc_date: datetime | None = None,
    category: str | None = None,
    entities: list[str] | None = None,
    metadata: dict[str, Any] | None = None,
    current_user: str | None = None,
    user_circles: list[str] | None = None,
) -> IngestResponse | None:
    """Replace a document's text in place and re-run extraction, entity derivation, chunks, and events."""
    clean_text = updated_text.strip()
    if not clean_text:
        raise ValueError("Updated text cannot be empty.")

    allowed_circles = shared_circles_for_sql(user_circles)
    with get_conn() as conn:
        existing = conn.execute(
            """
            SELECT id, source_type, title, doc_date, ingested_by, category,
                   people, entities, tags, metadata, s3_bucket, s3_key, mime_type,
                   visibility, COALESCE(domain, 'household') AS domain,
                   owner_user, external_source, external_id, external_url,
                   parent_document_id, supersedes_document_id
            FROM documents
            WHERE id = %s::uuid
              AND (
                  visibility = ANY(%s::text[])
                  OR (%s::text IS NOT NULL AND lower(COALESCE(owner_user, ingested_by, '')) = lower(%s))
              )
            """,
            (str(document_id), allowed_circles, current_user, current_user),
        ).fetchone()

    if not existing:
        return None

    new_hash = _sha256_bytes(clean_text.encode("utf-8"))
    merged_meta = dict(existing["metadata"] or {})
    if metadata:
        merged_meta.update(metadata)
    merged_meta["refined_at"] = datetime.now(timezone.utc).isoformat()

    return _finalize_document_content(
        existing_doc_id=existing["id"],
        source_type=existing["source_type"],
        raw_text=clean_text,
        content_hash=new_hash,
        title=title,
        doc_date=doc_date or existing["doc_date"],
        ingested_by=existing["ingested_by"],
        category=category,
        entities=entities,
        metadata=merged_meta,
        s3_bucket=existing["s3_bucket"],
        s3_key=existing["s3_key"],
        mime_type=existing["mime_type"],
        visibility=existing.get("visibility") or "household",
        domain=existing.get("domain") or "household",
        owner_user=existing.get("owner_user") or existing["ingested_by"],
        external_source=existing.get("external_source"),
        external_id=existing.get("external_id"),
        external_url=existing.get("external_url"),
        parent_document_id=existing.get("parent_document_id"),
        supersedes_document_id=existing.get("supersedes_document_id"),
        replace_children=True,
    )


def ingest_content(
    *,
    source_type: str,
    raw_text: str,
    content_hash: str,
    title: str | None = None,
    doc_date: datetime | None = None,
    ingested_by: str | None = None,
    category: str | None = None,
    people: list[str] | None = None,
    entities: list[str] | None = None,
    tags: list[str] | None = None,
    metadata: dict[str, Any] | None = None,
    s3_bucket: str | None = None,
    s3_key: str | None = None,
    mime_type: str | None = None,
    visibility: str = "household",
    domain: str = "household",
    owner_user: str | None = None,
    external_source: str | None = None,
    external_id: str | None = None,
    external_url: str | None = None,
    parent_document_id: UUID | None = None,
    supersedes_document_id: UUID | None = None,
    user_circles: list[str] | None = None,
) -> IngestResponse:
    resolved_owner = owner_user or ingested_by
    resolved_vis = normalize_circle(visibility, "household")
    existing, effective_hash, effective_ext_id = _resolve_dedupe_and_hash(
        content_hash=content_hash,
        external_source=external_source,
        external_id=external_id,
        owner_user=resolved_owner,
        visibility=resolved_vis,
        user_circles=user_circles,
    )
    if existing:
        return existing
    return _finalize_document_content(
        existing_doc_id=None,
        source_type=source_type,
        raw_text=raw_text,
        content_hash=effective_hash,
        title=title,
        doc_date=doc_date,
        ingested_by=ingested_by,
        category=category,
        people=people,
        entities=entities,
        tags=tags,
        metadata=metadata,
        s3_bucket=s3_bucket,
        s3_key=s3_key,
        mime_type=mime_type,
        visibility=resolved_vis,
        domain=domain,
        owner_user=resolved_owner,
        external_source=external_source,
        external_id=effective_ext_id,
        external_url=external_url,
        parent_document_id=parent_document_id,
        supersedes_document_id=supersedes_document_id,
    )


def ingest_note(
    payload: NoteIngestRequest,
    *,
    user_circles: list[str] | None = None,
) -> IngestResponse:
    content_hash = _sha256_bytes(payload.text.strip().encode("utf-8"))
    return ingest_content(
        source_type="note",
        raw_text=payload.text.strip(),
        content_hash=content_hash,
        title=payload.title,
        doc_date=payload.doc_date,
        ingested_by=payload.ingested_by,
        category=payload.category,
        people=payload.people,
        entities=payload.entities,
        tags=payload.tags,
        metadata=payload.metadata,
        mime_type="text/plain",
        visibility=payload.visibility,
        domain=payload.domain,
        owner_user=payload.owner_user or payload.ingested_by,
        external_source=payload.external_source,
        external_id=payload.external_id,
        external_url=payload.external_url,
        parent_document_id=payload.parent_document_id,
        supersedes_document_id=payload.supersedes_document_id,
        user_circles=user_circles,
    )


def _background_process_file(
    *,
    doc_id: UUID,
    temp_path: Path,
    filename: str,
    content_type: str | None,
    source_type: str,
    content_hash: str,
    size_bytes: int,
    title: str | None,
    caption: str | None,
    ingested_by: str | None,
    category: str | None,
    entities: list[str] | None,
    doc_date: datetime | None,
    s3_bucket: str | None,
    s3_key: str | None,
    resolved_mime: str,
    visibility: str = "household",
    domain: str = "household",
    owner_user: str | None = None,
    external_source: str | None = None,
    external_id: str | None = None,
    external_url: str | None = None,
    parent_document_id: UUID | None = None,
) -> None:
    def _progress(stage: str, detail: dict[str, Any]) -> None:
        update_document_progress(doc_id, stage, detail, status="processing")

    try:
        raw_text, used_ocr, page_count = _extract_file_from_path(
            temp_path, filename, content_type, progress_cb=_progress
        )
        clean_caption = (caption or "").strip()
        if clean_caption and raw_text:
            raw_text = f"{clean_caption}\n\n{raw_text}"
        elif clean_caption and not raw_text:
            raw_text = clean_caption

        if not raw_text:
            raise ValueError("No readable text or visual details could be extracted from this file.")

        meta: dict[str, Any] = {
            "original_filename": filename,
            "size_bytes": size_bytes,
            "vision_ocr": used_ocr,
        }
        if page_count is not None:
            meta["page_count"] = page_count

        _finalize_document_content(
            existing_doc_id=doc_id,
            source_type=source_type,
            raw_text=raw_text,
            content_hash=content_hash,
            title=title,
            doc_date=doc_date,
            ingested_by=ingested_by,
            category=category,
            entities=entities,
            metadata=meta,
            s3_bucket=s3_bucket,
            s3_key=s3_key,
            mime_type=resolved_mime,
            visibility=visibility,
            domain=domain,
            owner_user=owner_user or ingested_by,
            external_source=external_source,
            external_id=external_id,
            external_url=external_url,
            parent_document_id=parent_document_id,
            progress_cb=_progress,
        )
        logger.info("Background ingestion completed for document %s (%s)", doc_id, filename)
    except Exception as exc:
        logger.exception("Background ingestion failed for document %s (%s)", doc_id, filename)
        with get_conn() as conn:
            conn.execute(
                """
                UPDATE documents
                SET status = 'failed',
                    progress_stage = 'failed',
                    progress_detail = %s::jsonb,
                    error_message = %s
                WHERE id = %s::uuid
                """,
                (json.dumps({"message": str(exc)[:300]}), str(exc)[:1000], str(doc_id)),
            )
            conn.commit()
    finally:
        try:
            temp_path.unlink(missing_ok=True)
        except OSError:
            pass


def process_queued_document(doc_id: UUID | str) -> IngestResponse:
    """Worker entrypoint: download any S3 object, extract/OCR, extract metadata, embed, and mark processed."""
    with get_conn() as conn:
        doc = conn.execute(
            """
            SELECT id, source_type, title, raw_text, s3_bucket, s3_key, mime_type,
                   content_hash, doc_date, ingested_by, category, people, entities, tags,
                   metadata, visibility, COALESCE(domain, 'household') AS domain,
                   owner_user, external_source, external_id,
                   external_url, parent_document_id, supersedes_document_id
            FROM documents
            WHERE id = %s::uuid
            """,
            (str(doc_id),),
        ).fetchone()

    if not doc:
        raise ValueError(f"Queued document {doc_id} no longer exists")

    def _progress(stage: str, detail: dict[str, Any]) -> None:
        update_document_progress(doc["id"], stage, detail, status="processing")

    meta = dict(doc["metadata"] or {})
    filename = str(meta.get("original_filename") or (doc["s3_key"].rsplit("/", 1)[-1] if doc["s3_key"] else "upload.bin"))
    caption = (meta.get("caption") or "").strip()
    is_image = _is_image_file(filename, doc["mime_type"])
    explicit_title = meta.get("explicit_title") or (doc["title"] if doc["title"] and doc["title"] != filename else None)

    if doc["s3_bucket"] and doc["s3_key"]:
        _progress("downloading", {"message": "Fetching file from storage…"})
        storage = get_storage_for_bucket(doc["s3_bucket"])
        if not storage.enabled:
            raise RuntimeError("Blob storage is not configured on worker")
        suffix = Path(filename).suffix or ".bin"
        with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
            tmp_path = Path(tmp.name)
        try:
            storage.download_to_path(doc["s3_bucket"], doc["s3_key"], tmp_path)
            raw_text, used_ocr, page_count = _extract_file_from_path(
                tmp_path, filename, doc["mime_type"], progress_cb=_progress
            )
            if caption and raw_text:
                raw_text = f"{caption}\n\n{raw_text}"
            elif caption and not raw_text:
                raw_text = caption

            if not raw_text:
                raise ValueError("No readable text or visual details could be extracted from this file.")

            extra_meta: dict[str, Any] = {"vision_ocr": used_ocr}
            if page_count is not None:
                extra_meta["page_count"] = page_count

            return _finalize_document_content(
                existing_doc_id=doc["id"],
                source_type=doc["source_type"],
                raw_text=raw_text,
                content_hash=doc["content_hash"] or _sha256_bytes(raw_text.encode("utf-8")),
                title=explicit_title or (None if is_image else filename),
                doc_date=doc["doc_date"],
                ingested_by=doc["ingested_by"],
                category=doc["category"] if doc["category"] and doc["category"] != "general" else None,
                people=doc["people"] or [],
                entities=doc["entities"] or [],
                tags=doc["tags"] or [],
                metadata=extra_meta,
                s3_bucket=doc["s3_bucket"],
                s3_key=doc["s3_key"],
                mime_type=doc["mime_type"],
                visibility=doc.get("visibility") or "household",
                domain=doc.get("domain") or "household",
                owner_user=doc.get("owner_user") or doc["ingested_by"],
                external_source=doc.get("external_source"),
                external_id=doc.get("external_id"),
                external_url=doc.get("external_url"),
                parent_document_id=doc.get("parent_document_id"),
                supersedes_document_id=doc.get("supersedes_document_id"),
                replace_children=True,
                progress_cb=_progress,
            )
        finally:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass

    raw_text = (doc["raw_text"] or "").strip()
    if not raw_text:
        raise ValueError("Queued document has neither an S3 file nor raw_text content.")
    return _finalize_document_content(
        existing_doc_id=doc["id"],
        source_type=doc["source_type"],
        raw_text=raw_text,
        content_hash=doc["content_hash"] or _sha256_bytes(raw_text.encode("utf-8")),
        title=explicit_title,
        doc_date=doc["doc_date"],
        ingested_by=doc["ingested_by"],
        category=doc["category"] if doc["category"] and doc["category"] != "general" else None,
        people=doc["people"] or [],
        entities=doc["entities"] or [],
        tags=doc["tags"] or [],
        metadata={},
        s3_bucket=doc["s3_bucket"],
        s3_key=doc["s3_key"],
        mime_type=doc["mime_type"],
        visibility=doc.get("visibility") or "household",
        domain=doc.get("domain") or "household",
        owner_user=doc.get("owner_user") or doc["ingested_by"],
        external_source=doc.get("external_source"),
        external_id=doc.get("external_id"),
        external_url=doc.get("external_url"),
        parent_document_id=doc.get("parent_document_id"),
        supersedes_document_id=doc.get("supersedes_document_id"),
        replace_children=True,
        progress_cb=_progress,
    )


def get_queue_status(
    current_user: str | None = None,
    user_circles: list[str] | None = None,
) -> dict[str, int]:
    counts = {"queued": 0, "running": 0, "completed": 0, "failed": 0, "dead": 0}
    allowed_circles = shared_circles_for_sql(user_circles)
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT j.status, COUNT(*)::int AS cnt
            FROM ingest_jobs j
            JOIN documents d ON d.id = j.document_id
            WHERE d.visibility = ANY(%s::text[])
               OR (%s::text IS NOT NULL AND lower(COALESCE(d.owner_user, d.ingested_by, '')) = lower(%s))
            GROUP BY j.status
            """,
            (allowed_circles, current_user, current_user),
        ).fetchall()
    for row in rows:
        st = str(row["status"])
        if st in counts:
            counts[st] = int(row["cnt"])
    return counts


def get_queue_activity(
    current_user: str | None = None,
    recent_limit: int = 5,
    user_circles: list[str] | None = None,
) -> dict[str, Any]:
    """Return active (queued/processing) and recently finished/failed uploads scoped by visibility."""
    allowed_circles = shared_circles_for_sql(user_circles)
    with get_conn() as conn:
        active_rows = conn.execute(
            """
            SELECT
                d.id,
                d.title,
                d.source_type,
                d.category,
                d.status,
                d.progress_stage,
                d.progress_detail,
                d.error_message,
                d.visibility,
                COALESCE(d.domain, 'household') AS domain,
                d.owner_user,
                d.ingested_at,
                d.updated_at,
                d.metadata->>'original_filename' AS original_filename
            FROM documents d
            WHERE d.status IN ('queued', 'processing')
              AND (
                  d.visibility = ANY(%s::text[])
                  OR (%s::text IS NOT NULL AND lower(COALESCE(d.owner_user, d.ingested_by, '')) = lower(%s))
              )
            ORDER BY d.ingested_at ASC
            LIMIT 25
            """,
            (allowed_circles, current_user, current_user),
        ).fetchall()

        recent_rows = conn.execute(
            """
            SELECT
                d.id,
                d.title,
                d.source_type,
                d.category,
                d.status,
                d.progress_stage,
                d.progress_detail,
                d.error_message,
                d.visibility,
                COALESCE(d.domain, 'household') AS domain,
                d.owner_user,
                d.ingested_at,
                d.updated_at,
                d.metadata->>'original_filename' AS original_filename
            FROM documents d
            WHERE d.status IN ('processed', 'failed')
              AND (d.s3_key IS NOT NULL OR EXISTS (SELECT 1 FROM ingest_jobs j WHERE j.document_id = d.id))
              AND d.updated_at >= now() - interval '24 hours'
              AND (
                  d.visibility = ANY(%s::text[])
                  OR (%s::text IS NOT NULL AND lower(COALESCE(d.owner_user, d.ingested_by, '')) = lower(%s))
              )
            ORDER BY d.updated_at DESC
            LIMIT %s
            """,
            (allowed_circles, current_user, current_user, recent_limit),
        ).fetchall()

    return {
        "active": [dict(r) for r in active_rows],
        "recent": [dict(r) for r in recent_rows],
    }


def retry_failed_document(
    document_id: UUID | str,
    current_user: str | None = None,
    user_circles: list[str] | None = None,
) -> dict[str, Any] | None:
    """Re-queue a failed document for worker processing (scoped by visibility)."""
    allowed_circles = shared_circles_for_sql(user_circles)
    with get_conn() as conn:
        row = conn.execute(
            """
            UPDATE documents
            SET status = 'queued',
                progress_stage = 'queued',
                progress_detail = '{"message": "Re-queued for processing…"}'::jsonb,
                error_message = NULL
            WHERE id = %s::uuid
              AND status = 'failed'
              AND (
                  visibility = ANY(%s::text[])
                  OR (%s::text IS NOT NULL AND lower(COALESCE(owner_user, ingested_by, '')) = lower(%s))
              )
            RETURNING id, title, status, progress_stage, progress_detail, metadata
            """,
            (str(document_id), allowed_circles, current_user, current_user),
        ).fetchone()
        if not row:
            return None
        row_meta = row["metadata"] if isinstance(row.get("metadata"), dict) else {}
        rec_imp = row_meta.get("recipe_import") if isinstance(row_meta.get("recipe_import"), dict) else None
        if rec_imp:
            retry_job_type = "import_recipe_url" if rec_imp.get("kind") == "url" else "import_recipe_note"
        elif isinstance(row_meta.get("smart_capture"), dict):
            retry_job_type = "smart_capture"
        else:
            retry_job_type = "process_document"
        conn.execute(
            """
            INSERT INTO ingest_jobs (document_id, job_type, status, priority)
            VALUES (%s::uuid, %s, 'queued', 1)
            """,
            (str(document_id), retry_job_type),
        )
        conn.commit()
    return {k: v for k, v in dict(row).items() if k != "metadata"}


def ingest_file_from_path(
    *,
    file_path: Path,
    filename: str,
    content_type: str | None,
    content_hash: str | None = None,
    size_bytes: int | None = None,
    ingested_by: str | None = None,
    title: str | None = None,
    caption: str | None = None,
    category: str | None = None,
    entities: list[str] | None = None,
    doc_date: datetime | None = None,
    visibility: str = "household",
    domain: str = "household",
    owner_user: str | None = None,
    external_source: str | None = None,
    external_id: str | None = None,
    external_url: str | None = None,
    parent_document_id: UUID | None = None,
    priority: int = 1,
    force_async: bool = False,
    cleanup_file: bool = True,
    user_circles: list[str] | None = None,
) -> IngestResponse:
    """Low-RAM file ingestion using streamed temp files, Garage S3, and durable worker queue."""
    settings = get_settings()
    resolved_visibility = normalize_circle(visibility, "household")
    resolved_domain = normalize_domain(domain, "household")
    resolved_owner = owner_user or ingested_by
    actual_size = size_bytes if size_bytes is not None else file_path.stat().st_size
    raw_file_hash = content_hash or _sha256_file(file_path)

    # Deduplicate BEFORE S3 upload or PDF parsing (strictly scoped to caller's visible docs)
    existing, file_hash, external_id = _resolve_dedupe_and_hash(
        content_hash=raw_file_hash,
        external_source=external_source,
        external_id=external_id,
        owner_user=resolved_owner,
        visibility=resolved_visibility,
        user_circles=user_circles,
    )
    if existing:
        if cleanup_file:
            file_path.unlink(missing_ok=True)
        return existing

    is_image = _is_image_file(filename, content_type)
    source_type = (
        "photo"
        if is_image
        else "pdf"
        if filename.lower().endswith(".pdf")
        else "email"
        if filename.lower().endswith(".eml")
        else "other"
    )
    resolved_mime = (
        _guess_image_mime(filename, content_type)
        if is_image
        else (content_type or "application/octet-stream")
    )

    s3_bucket: str | None = None
    s3_key: str | None = None
    storage = get_storage()
    if storage.enabled:
        s3_bucket, s3_key = storage.upload_file_path(
            file_path=file_path,
            filename=filename,
            content_hash=file_hash,
            content_type=resolved_mime,
        )

    # Fast durable Postgres queue path (when worker pod is enabled & file is persisted in S3)
    if settings.use_async_worker_queue and s3_bucket and s3_key:
        placeholder_title = title or filename
        queued_meta: dict[str, Any] = {
            "original_filename": filename,
            "size_bytes": actual_size,
        }
        if title:
            queued_meta["explicit_title"] = title
        if caption and caption.strip():
            queued_meta["caption"] = caption.strip()
        queued_detail = {"message": "Queued for background processing…"}

        try:
            with get_conn() as conn:
                row = conn.execute(
                    """
                    INSERT INTO documents (
                        source_type, title, raw_text, s3_bucket, s3_key, mime_type,
                        content_hash, doc_date, ingested_by, category, entities, metadata,
                        visibility, domain, owner_user, external_source, external_id, external_url,
                        parent_document_id, status, progress_stage, progress_detail
                    )
                    VALUES (
                        %s, %s, '', %s, %s, %s,
                        %s, %s, %s, %s, %s, %s::jsonb,
                        %s, %s, %s, %s, %s, %s,
                        %s, 'queued', 'queued', %s::jsonb
                    )
                    RETURNING id
                    """,
                    (
                        source_type,
                        placeholder_title,
                        s3_bucket,
                        s3_key,
                        resolved_mime,
                        file_hash,
                        doc_date,
                        ingested_by,
                        category or "general",
                        entities or [],
                        json.dumps(queued_meta),
                        resolved_visibility,
                        resolved_domain,
                        resolved_owner,
                        external_source,
                        external_id,
                        external_url,
                        str(parent_document_id) if parent_document_id else None,
                        json.dumps(queued_detail),
                    ),
                ).fetchone()
                doc_id = row["id"]
                conn.execute(
                    """
                    INSERT INTO ingest_jobs (document_id, job_type, status, priority)
                    VALUES (%s::uuid, 'process_document', 'queued', %s)
                    """,
                    (str(doc_id), priority),
                )
                conn.commit()
        finally:
            if cleanup_file:
                file_path.unlink(missing_ok=True)

        return IngestResponse(
            document_id=doc_id,
            deduplicated=False,
            status="queued",
            progress_stage="queued",
            progress_detail=queued_detail,
            visibility=resolved_visibility,
            domain=resolved_domain,
            owner_user=resolved_owner,
            external_source=external_source,
            external_id=external_id,
            external_url=external_url,
            parent_document_id=parent_document_id,
            title=placeholder_title,
            category=category or "general",
            entities=entities or [],
            s3_key=s3_key,
        )

    # Fallback in-process background thread for large files when no external worker queue is active
    if force_async or actual_size > ASYNC_FILE_THRESHOLD_BYTES:
        placeholder_title = title or filename
        init_detail = {"message": "Processing large file in background…"}
        with get_conn() as conn:
            row = conn.execute(
                """
                INSERT INTO documents (
                    source_type, title, raw_text, s3_bucket, s3_key, mime_type,
                    content_hash, doc_date, ingested_by, category, entities, metadata,
                    visibility, domain, owner_user, external_source, external_id, external_url,
                    parent_document_id, status, progress_stage, progress_detail
                )
                VALUES (
                    %s, %s, '', %s, %s, %s,
                    %s, %s, %s, %s, %s, %s::jsonb,
                    %s, %s, %s, %s, %s, %s,
                    %s, 'processing', 'extracting', %s::jsonb
                )
                RETURNING id
                """,
                (
                    source_type,
                    placeholder_title,
                    s3_bucket,
                    s3_key,
                    resolved_mime,
                    file_hash,
                    doc_date,
                    ingested_by,
                    category or "general",
                    entities or [],
                    json.dumps({"original_filename": filename, "size_bytes": actual_size}),
                    resolved_visibility,
                    resolved_domain,
                    resolved_owner,
                    external_source,
                    external_id,
                    external_url,
                    str(parent_document_id) if parent_document_id else None,
                    json.dumps(init_detail),
                ),
            ).fetchone()
            conn.commit()
        doc_id = row["id"]

        worker = threading.Thread(
            target=_background_process_file,
            kwargs={
                "doc_id": doc_id,
                "temp_path": file_path,
                "filename": filename,
                "content_type": content_type,
                "source_type": source_type,
                "content_hash": file_hash,
                "size_bytes": actual_size,
                "title": title,
                "caption": caption,
                "ingested_by": ingested_by,
                "category": category,
                "entities": entities,
                "doc_date": doc_date,
                "s3_bucket": s3_bucket,
                "s3_key": s3_key,
                "resolved_mime": resolved_mime,
                "visibility": resolved_visibility,
                "domain": resolved_domain,
                "owner_user": resolved_owner,
                "external_source": external_source,
                "external_id": external_id,
                "external_url": external_url,
                "parent_document_id": parent_document_id,
            },
            daemon=True,
        )
        worker.start()

        return IngestResponse(
            document_id=doc_id,
            deduplicated=False,
            status="processing",
            progress_stage="extracting",
            progress_detail=init_detail,
            visibility=resolved_visibility,
            domain=resolved_domain,
            owner_user=resolved_owner,
            external_source=external_source,
            external_id=external_id,
            external_url=external_url,
            parent_document_id=parent_document_id,
            title=placeholder_title,
            category=category or "general",
            entities=entities or [],
            s3_key=s3_key,
        )

    # Small files when worker queue is disabled: process synchronously and clean up temp file
    try:
        raw_text, used_ocr, page_count = _extract_file_from_path(file_path, filename, content_type)
        clean_caption = (caption or "").strip()
        if clean_caption and raw_text:
            raw_text = f"{clean_caption}\n\n{raw_text}"
        elif clean_caption and not raw_text:
            raw_text = clean_caption

        if not raw_text:
            raise ValueError("No readable text or visual details could be extracted from this file.")

        meta: dict[str, Any] = {
            "original_filename": filename,
            "size_bytes": actual_size,
            "vision_ocr": used_ocr,
        }
        if page_count is not None:
            meta["page_count"] = page_count

        return _finalize_document_content(
            existing_doc_id=None,
            source_type=source_type,
            raw_text=raw_text,
            content_hash=file_hash,
            title=title or (None if is_image else filename),
            doc_date=doc_date,
            ingested_by=ingested_by,
            category=category,
            entities=entities,
            metadata=meta,
            s3_bucket=s3_bucket,
            s3_key=s3_key,
            mime_type=resolved_mime,
            visibility=resolved_visibility,
            domain=resolved_domain,
            owner_user=resolved_owner,
            external_source=external_source,
            external_id=external_id,
            external_url=external_url,
            parent_document_id=parent_document_id,
        )
    finally:
        if cleanup_file:
            file_path.unlink(missing_ok=True)


def ingest_uploaded_file(
    *,
    data: bytes,
    filename: str,
    content_type: str | None,
    ingested_by: str | None = None,
    title: str | None = None,
    caption: str | None = None,
    category: str | None = None,
    entities: list[str] | None = None,
    doc_date: datetime | None = None,
) -> IngestResponse:
    """Backward-compatible wrapper for callers passing raw bytes."""
    suffix = Path(filename).suffix or ".bin"
    with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
        tmp.write(data)
        tmp_path = Path(tmp.name)
    return ingest_file_from_path(
        file_path=tmp_path,
        filename=filename,
        content_type=content_type,
        content_hash=_sha256_bytes(data),
        size_bytes=len(data),
        ingested_by=ingested_by,
        title=title,
        caption=caption,
        category=category,
        entities=entities,
        doc_date=doc_date,
        cleanup_file=True,
    )


def ingest_paperless_document(payload: PaperlessWebhookRequest) -> IngestResponse:
    """Ingest a document pushed from Paperless-ngx (via post-consumption webhook or API fetch)."""
    settings = get_settings()
    content = (payload.content or "").strip()
    title = payload.title
    created = payload.created
    correspondent = payload.correspondent
    doc_type = payload.document_type
    tags = list(payload.tags or [])
    paperless_url = payload.paperless_url

    # If Paperless sent only `paperless_id` without body content, fetch via Paperless REST API
    if not content and settings.paperless_url and settings.paperless_token:
        base = settings.paperless_url.rstrip("/")
        headers = {"Authorization": f"Token {settings.paperless_token}"}
        with httpx.Client(timeout=30.0) as client:
            resp = client.get(f"{base}/api/documents/{payload.paperless_id}/", headers=headers)
            resp.raise_for_status()
            doc_json = resp.json()
        content = (doc_json.get("content") or "").strip()
        title = title or doc_json.get("title")
        if not created and doc_json.get("created"):
            try:
                created = datetime.fromisoformat(str(doc_json["created"]).replace("Z", "+00:00"))
            except ValueError:
                pass
        if not paperless_url:
            paperless_url = f"{base}/documents/{payload.paperless_id}/details"

    if not content:
        raise ValueError("Paperless document has no OCR text content yet.")

    if not paperless_url and settings.paperless_url:
        paperless_url = f"{settings.paperless_url.rstrip('/')}/documents/{payload.paperless_id}/details"

    header_bits = [
        f"Correspondent: {correspondent}" if correspondent else "",
        f"Document Type: {doc_type}" if doc_type else "",
    ]
    header_prefix = "\n".join(b for b in header_bits if b)
    full_text = f"{header_prefix}\n\n{content}" if header_prefix else content

    content_hash = _sha256_bytes(f"paperless:{payload.paperless_id}:{content}".encode("utf-8"))
    merged_tags = sorted({*(t.strip().lower() for t in tags if t.strip()), "paperless"})
    entities_seed = [correspondent] if correspondent else []

    return ingest_content(
        source_type="pdf",
        raw_text=full_text,
        content_hash=content_hash,
        title=title or f"Paperless Document #{payload.paperless_id}",
        doc_date=created,
        ingested_by="paperless-ngx",
        entities=entities_seed,
        tags=merged_tags,
        metadata={
            "paperless_id": str(payload.paperless_id),
            "paperless_url": paperless_url,
            "correspondent": correspondent,
            "document_type": doc_type,
            "original_filename": payload.original_filename,
        },
        mime_type="application/pdf",
        external_source="paperless",
        external_id=str(payload.paperless_id),
        external_url=paperless_url,
    )


def derive_entities_for_document(
    document_id: str,
    *,
    current_user: str | None = None,
    user_circles: list[str] | None = None,
) -> dict[str, Any] | None:
    """Re-extract and upsert durable household entities/facts from an already stored document."""
    allowed_circles = shared_circles_for_sql(user_circles)
    with get_conn() as conn:
        doc = conn.execute(
            """
            SELECT id, title, raw_text, doc_date, ingested_at, ingested_by, people, entities,
                   visibility, COALESCE(domain, 'household') AS domain, owner_user
            FROM documents
            WHERE id = %s::uuid
              AND (
                  visibility = ANY(%s::text[])
                  OR (%s::text IS NOT NULL AND lower(COALESCE(owner_user, ingested_by, '')) = lower(%s))
              )
            """,
            (str(document_id), allowed_circles, current_user, current_user),
        ).fetchone()
    if not doc:
        return None

    # Privacy & domain guardrail: never derive global Household Directory entities from
    # private/restricted circle documents or non-household domains (e.g. finance/kitchen).
    if (doc.get("visibility") or "household") != "household" or (doc.get("domain") or "household") != "household":
        raise PermissionError(
            "Deriving shared household entities is only allowed for household-visible documents in the household domain."
        )

    core_entities = list_core_entities()
    author_person = resolve_known_person(doc["ingested_by"])
    ref_dt = doc["doc_date"] or doc["ingested_at"]
    llm = LLMClient()
    if not llm.enabled:
        raise RuntimeError("LLM_API_KEY is not configured")

    extracted = llm.extract_metadata(
        raw_text=doc["raw_text"],
        people_roster=core_entities,
        reference_date=ref_dt.date() if ref_dt else None,
        author=author_person,
    )
    if not extracted:
        return {
            "document_id": str(doc["id"]),
            "title": doc["title"],
            "derived_entities": [],
            "people": doc["people"] or [],
            "entities": doc["entities"] or [],
        }

    derived = upsert_derived_entities(extracted.discovered_entities)
    derived_names = [d["canonical_name"] for d in derived]

    merged_people = _dedupe_entities((doc["people"] or []) + extracted.people)
    merged_entities = _dedupe_entities(
        (doc["entities"] or []) + merged_people + derived_names + extracted.entities
    )

    with get_conn() as conn:
        conn.execute(
            """
            UPDATE documents
            SET people = %s,
                entities = %s
            WHERE id = %s::uuid
            """,
            (merged_people, merged_entities, str(doc["id"])),
        )
        if merged_people:
            conn.execute(
                """
                UPDATE events
                SET people = %s
                WHERE document_id = %s::uuid
                  AND cardinality(people) = 0
                """,
                (merged_people, str(doc["id"])),
            )
        if merged_entities:
            conn.execute(
                """
                UPDATE events
                SET entities = (
                    SELECT ARRAY(SELECT DISTINCT x FROM unnest(events.entities || %s::text[]) AS x)
                )
                WHERE document_id = %s::uuid
                """,
                (merged_entities, str(doc["id"])),
            )
        conn.commit()

    return {
        "document_id": str(doc["id"]),
        "title": doc["title"],
        "derived_entities": derived,
        "people": merged_people,
        "entities": merged_entities,
    }
