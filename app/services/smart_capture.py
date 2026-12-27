"""Non-blocking async S3 Smart Capture queue & worker wrapper (`job_type = "smart_capture"`).

Stages uploaded files (from either interactive OmniComposer chat OR headless pipes like
`Vault -> Inbox` Save) into Garage S3 / BlobStore + Postgres `ingest_jobs` in < 300ms
so HTTP endpoints never block on multi-page OCR or deal extraction.

All classification, Domain Access Policy clamping, and domain-handler dispatch are
delegated to the single core router in `app.services.capture_router.dispatch_capture`.
"""

from __future__ import annotations

import hashlib
import json
import logging
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from app.config import get_settings
from app.db import get_conn
from app.schemas import IngestResponse
from app.services.capture_router import dispatch_capture, route_headless_capture  # noqa: F401
from app.services.household import normalize_circle
from app.services.ingest import enqueue_ingest_job, update_document_progress
from app.storage import get_storage

logger = logging.getLogger(__name__)


def _stage_attachments_to_storage(
    storage: Any,
    effective_attachments: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Upload local temp files to BlobStore and return serializable staged-file descriptors."""
    staged_files: list[dict[str, Any]] = []
    for att in effective_attachments:
        fp = Path(att["file_path"])
        fname = str(att.get("filename") or fp.name)
        ctype = str(att.get("content_type") or "application/octet-stream")
        chash = str(att.get("content_hash") or hashlib.sha256(fp.read_bytes()).hexdigest())
        size_bytes = int(att.get("size_bytes") or fp.stat().st_size)
        bucket, key = storage.upload_file_path(fp, fname, chash, content_type=ctype)
        item: dict[str, Any] = {
            "filename": fname,
            "content_type": ctype,
            "content_hash": chash,
            "size_bytes": size_bytes,
            "bucket": bucket,
            "s3_key": key,
        }
        if att.get("title"):
            item["title"] = str(att["title"])
        if att.get("caption"):
            item["caption"] = str(att["caption"])
        staged_files.append(item)
    return staged_files


def _tracking_source_type(staged_files: list[dict[str, Any]]) -> str:
    first_ctype = (staged_files[0]["content_type"] if staged_files else "").lower()
    first_fname = (staged_files[0]["filename"] if staged_files else "").lower()
    if "pdf" in first_ctype or first_fname.endswith(".pdf"):
        return "pdf"
    if first_ctype.startswith("image/"):
        return "photo"
    if first_ctype.startswith("audio/"):
        return "audio"
    return "other"


def enqueue_smart_capture(
    *,
    thread_id: UUID | str,
    thread_title: str,
    owner_user: str,
    user_circles: list[str] | None,
    effective_attachments: list[dict[str, Any]],
    text: str | None = None,
    title: str | None = None,
    caption: str | None = None,
    category: str | None = None,
    entities: list[str] | None = None,
    doc_date: datetime | None = None,
    visibility: str = "household",
    domain: str = "household",
) -> dict[str, Any]:
    """Interactive chat wrapper: stage files to BlobStore, create placeholder reply & queue `smart_capture`."""
    storage = get_storage()
    if not storage.enabled:
        raise RuntimeError("BlobStore is not enabled; cannot enqueue async smart_capture.")

    batch_id = uuid4().hex[:12]
    resolved_vis = normalize_circle(visibility, "household")
    clean_text = (text or "").strip()
    staged_files = _stage_attachments_to_storage(storage, effective_attachments)

    filenames = [f["filename"] for f in staged_files]
    if len(filenames) > 1:
        label = f"{len(filenames)} files ({filenames[0]} + {len(filenames) - 1} more)"
        user_display = f"Attached {len(filenames)} files: {', '.join(filenames)}" + (
            f"\n{clean_text}" if clean_text else ""
        )
    else:
        label = filenames[0]
        user_display = f"Attached {filenames[0]}" + (f"\n{clean_text}" if clean_text else "")

    placeholder_reply = (
        f"Queued **{label}** — classifying and extracting in the background. "
        "You can keep using Krakari; this message will update automatically when ready."
    )

    user_meta: dict[str, Any] = {"batch_id": batch_id}
    if resolved_vis != "household":
        user_meta["visibility"] = resolved_vis

    new_title = thread_title
    if new_title == "New Chat":
        new_title = (clean_text[:55] if clean_text else f"Upload: {label}")[:60]

    with get_conn() as conn:
        user_row = conn.execute(
            """
            INSERT INTO chat_messages (thread_id, role, content, metadata)
            VALUES (%s::uuid, 'user', %s, %s::jsonb)
            RETURNING id, thread_id, role, content, sources, tool_calls, metadata, created_at
            """,
            (str(thread_id), user_display, json.dumps(user_meta)),
        ).fetchone()

        assistant_row = conn.execute(
            """
            INSERT INTO chat_messages (thread_id, role, content, sources, tool_calls, metadata)
            VALUES (%s::uuid, 'assistant', %s, '[]'::jsonb, %s::jsonb, %s::jsonb)
            RETURNING id, thread_id, role, content, sources, tool_calls, metadata, created_at
            """,
            (
                str(thread_id),
                placeholder_reply,
                json.dumps(["smart_capture"]),
                json.dumps({"smart_capture_status": "queued", "batch_id": batch_id}),
            ),
        ).fetchone()
        assistant_msg_id = str(assistant_row["id"])

        job_payload = {
            "batch_id": batch_id,
            "headless": False,
            "thread_id": str(thread_id),
            "assistant_message_id": assistant_msg_id,
            "owner_user": owner_user,
            "user_circles": list(user_circles or ["household"]),
            "explicit_domain": domain,
            "category": category,
            "title": title,
            "caption": caption,
            "text": clean_text,
            "entities": entities or [],
            "doc_date": doc_date.isoformat() if doc_date else None,
            "visibility": resolved_vis,
            "staged_files": staged_files,
            "allow_text_classification": False,
        }
        tracking_hash = hashlib.sha256(f"smart_capture:{batch_id}:{uuid4().hex}".encode("utf-8")).hexdigest()
        doc_row = conn.execute(
            """
            INSERT INTO documents (
                source_type, title, summary, raw_text, category, people, entities, tags,
                content_hash, ingested_by, owner_user, visibility, domain,
                status, progress_stage, progress_detail, metadata
            )
            VALUES (
                %s, %s, %s, '', 'general', '{}', '{}', '{}',
                %s, %s, %s, %s, 'smart_capture',
                'queued', 'queued', %s::jsonb, %s::jsonb
            )
            RETURNING id
            """,
            (
                _tracking_source_type(staged_files),
                f"Upload: {label}",
                "Queued for background classification & extraction",
                tracking_hash,
                owner_user,
                owner_user,
                resolved_vis,
                json.dumps({"message": f"Queued {label} for classification…", "percent": 5}),
                json.dumps({"smart_capture": job_payload}),
            ),
        ).fetchone()
        tracking_doc_id = doc_row["id"]

        updated_thread = conn.execute(
            """
            UPDATE chat_threads
            SET title = %s, updated_at = now()
            WHERE id = %s::uuid
            RETURNING id, owner_user, title, tuning_context, is_shared, archived, created_at, updated_at
            """,
            (new_title, str(thread_id)),
        ).fetchone()
        msg_count = conn.execute(
            "SELECT count(*) AS cnt FROM chat_messages WHERE thread_id = %s::uuid",
            (str(thread_id),),
        ).fetchone()["cnt"]
        conn.commit()

    enqueue_ingest_job(tracking_doc_id, priority=1, job_type="smart_capture")

    thread_out = dict(updated_thread)
    thread_out["message_count"] = int(msg_count)
    return {
        "thread": thread_out,
        "user_message": dict(user_row),
        "assistant_message": dict(assistant_row),
    }


def enqueue_headless_smart_capture(
    *,
    owner_user: str,
    visibility: str = "household",
    user_circles: list[str] | None = None,
    explicit_domain: str | None = None,
    category: str | None = None,
    title: str | None = None,
    caption: str | None = None,
    text: str | None = None,
    tags: list[str] | None = None,
    attachments: list[dict[str, Any]] | None = None,
    external_source: str | None = None,
    external_id: str | None = None,
    external_url: str | None = None,
    priority: int = 1,
    allow_text_classification: bool = True,
    notify_deal_matches: bool = True,
    suggestion_id: str | None = None,
) -> dict[str, Any]:
    """Non-blocking headless wrapper: stage attachments to S3 and enqueue `smart_capture` with zero chat messages.

    Used by interactive HTTP triggers (e.g. `Vault -> Inbox` Save button) when heavy attachments
    are present so large circular PDFs / quotes never block or time out the HTTP request.
    """
    storage = get_storage()
    if not storage.enabled:
        raise RuntimeError("BlobStore is not enabled; cannot enqueue headless smart_capture.")

    batch_id = uuid4().hex[:12]
    resolved_vis = normalize_circle(visibility, "household")
    clean_text = (text or "").strip()
    staged_files = _stage_attachments_to_storage(storage, list(attachments or []))

    label = (title or (staged_files[0]["filename"] if staged_files else "Headless capture"))[:140]
    job_payload = {
        "batch_id": batch_id,
        "headless": True,
        "owner_user": owner_user,
        "user_circles": list(user_circles or ["household"]),
        "explicit_domain": explicit_domain or "household",
        "category": category,
        "title": title,
        "caption": caption,
        "text": clean_text,
        "tags": list(tags or []),
        "visibility": resolved_vis,
        "staged_files": staged_files,
        "external_source": external_source,
        "external_id": external_id,
        "external_url": external_url,
        "priority": priority,
        "allow_text_classification": allow_text_classification,
        "notify_deal_matches": notify_deal_matches,
        "suggestion_id": suggestion_id,
    }
    tracking_hash = hashlib.sha256(f"smart_capture_headless:{batch_id}:{uuid4().hex}".encode("utf-8")).hexdigest()
    with get_conn() as conn:
        doc_row = conn.execute(
            """
            INSERT INTO documents (
                source_type, title, summary, raw_text, category, people, entities, tags,
                content_hash, ingested_by, owner_user, visibility, domain,
                status, progress_stage, progress_detail, metadata
            )
            VALUES (
                %s, %s, %s, '', 'general', '{}', '{}', '{}',
                %s, %s, %s, %s, 'smart_capture',
                'queued', 'queued', %s::jsonb, %s::jsonb
            )
            RETURNING id
            """,
            (
                _tracking_source_type(staged_files) if staged_files else "note",
                label,
                "Queued for background classification & extraction",
                tracking_hash,
                owner_user,
                owner_user,
                resolved_vis,
                json.dumps({"message": f"Queued {label} for classification…", "percent": 5}),
                json.dumps({"smart_capture": job_payload}),
            ),
        ).fetchone()
        tracking_doc_id = str(doc_row["id"])
        conn.commit()

    enqueue_ingest_job(tracking_doc_id, priority=priority, job_type="smart_capture")
    return {
        "ok": True,
        "queued": True,
        "document_id": tracking_doc_id,
        "domain": "smart_capture",
        "visibility": resolved_vis,
        "attachments_queued": len(staged_files),
    }


def _update_chat_assistant_message(
    assistant_message_id: str,
    *,
    content: str,
    tool_calls: list[str],
    metadata: dict[str, Any],
    thread_id: str | None = None,
    new_thread_title: str | None = None,
) -> None:
    with get_conn() as conn:
        conn.execute(
            """
            UPDATE chat_messages
            SET content = %s,
                tool_calls = %s::jsonb,
                metadata = %s::jsonb
            WHERE id = %s::uuid
            """,
            (content, json.dumps(tool_calls), json.dumps(metadata, default=str), assistant_message_id),
        )
        if thread_id and new_thread_title:
            conn.execute(
                """
                UPDATE chat_threads
                SET title = %s, updated_at = now()
                WHERE id = %s::uuid AND (title = 'New Chat' OR title LIKE 'Upload:%%')
                """,
                (new_thread_title[:60], thread_id),
            )
        conn.commit()


def process_smart_capture(tracking_doc_id: UUID | str) -> IngestResponse:
    """Worker handler for `job_type='smart_capture'` (both interactive chat & headless payloads)."""
    with get_conn() as conn:
        row = conn.execute(
            "SELECT id, title, metadata FROM documents WHERE id = %s::uuid",
            (str(tracking_doc_id),),
        ).fetchone()
    if not row:
        raise ValueError(f"Smart capture tracking document {tracking_doc_id} not found")

    meta = row.get("metadata") or {}
    payload = meta.get("smart_capture")
    if not isinstance(payload, dict):
        raise ValueError(f"Document {tracking_doc_id} missing smart_capture payload")

    staged_files: list[dict[str, Any]] = payload.get("staged_files") or []
    assistant_msg_id = str(payload.get("assistant_message_id") or "")
    thread_id = str(payload.get("thread_id") or "")
    suggestion_id = str(payload.get("suggestion_id") or "") or None
    owner_user = str(payload.get("owner_user") or get_settings().default_user)
    user_circles = payload.get("user_circles") or ["household"]
    visibility = str(payload.get("visibility") or "household")
    clean_text = str(payload.get("text") or "").strip()
    caption = payload.get("caption")
    title = payload.get("title")
    category = payload.get("category")
    entities = payload.get("entities") or None
    tags = payload.get("tags") or None
    doc_date = datetime.fromisoformat(payload["doc_date"]) if payload.get("doc_date") else None
    explicit_domain = str(payload.get("explicit_domain") or "household")
    external_source = payload.get("external_source")
    external_id = payload.get("external_id")
    external_url = payload.get("external_url")
    allow_text_classification = bool(payload.get("allow_text_classification", False))
    notify_deal_matches = bool(payload.get("notify_deal_matches", True))
    priority = int(payload.get("priority") or 1)

    storage = get_storage()
    tmp_paths: list[Path] = []
    local_attachments: list[dict[str, Any]] = []

    update_document_progress(
        tracking_doc_id,
        "classifying",
        {"message": f"Classifying {len(staged_files) or 1} item(s)…", "percent": 20},
        status="processing",
    )

    def _progress(stage: str, detail: dict[str, Any]) -> None:
        update_document_progress(tracking_doc_id, stage, detail, status="processing")

    try:
        for sf in staged_files:
            suffix = Path(sf["filename"]).suffix or ".bin"
            with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
                tmp_path = Path(tmp.name)
            tmp_paths.append(tmp_path)
            storage.download_to_path(sf["bucket"], sf["s3_key"], tmp_path)
            local_attachments.append({**sf, "file_path": tmp_path})

        outcome = dispatch_capture(
            owner_user=owner_user,
            visibility=visibility,
            user_circles=user_circles,
            explicit_domain=explicit_domain,
            category=category,
            title=title,
            caption=caption,
            text=clean_text,
            entities=entities,
            tags=tags,
            doc_date=doc_date,
            attachments=local_attachments,
            external_source=external_source,
            external_id=external_id,
            external_url=external_url,
            priority=priority,
            cleanup_attachments=False,
            allow_text_classification=allow_text_classification,
            notify_deal_matches=notify_deal_matches,
            progress_cb=_progress,
        )

        if assistant_msg_id:
            _update_chat_assistant_message(
                assistant_msg_id,
                content=outcome.chat_markdown,
                tool_calls=outcome.chat_tool_calls or ["smart_capture"],
                metadata=outcome.chat_metadata or {"domain": outcome.domain, "smart_capture_status": "done"},
                thread_id=thread_id,
                new_thread_title=outcome.thread_title,
            )

        with get_conn() as conn:
            conn.execute(
                """
                UPDATE documents
                SET title = %s,
                    summary = %s,
                    status = 'processed',
                    progress_stage = 'done',
                    progress_detail = %s::jsonb,
                    updated_at = now()
                WHERE id = %s::uuid
                """,
                (
                    outcome.title,
                    outcome.summary[:240],
                    json.dumps({"message": outcome.title or "Completed", "percent": 100}),
                    str(tracking_doc_id),
                ),
            )
            if suggestion_id and outcome.document_id:
                try:
                    UUID(str(outcome.document_id))
                    conn.execute(
                        """
                        UPDATE gmail_sync_suggestions
                        SET document_id = %s::uuid
                        WHERE id = %s::uuid
                        """,
                        (str(outcome.document_id), suggestion_id),
                    )
                except ValueError:
                    pass
            conn.commit()

        return IngestResponse(
            document_id=UUID(str(tracking_doc_id)),
            title=outcome.title,
            summary=outcome.summary[:240],
            category=outcome.category,
            chunks_created=outcome.chunks_created,
            events_created=outcome.events_created,
            status="processed",
        )
    except Exception as exc:
        if assistant_msg_id:
            try:
                _update_chat_assistant_message(
                    assistant_msg_id,
                    content=f"Background processing failed: {str(exc)[:300]}",
                    tool_calls=["smart_capture"],
                    metadata={"smart_capture_status": "failed", "error": str(exc)[:300]},
                )
            except Exception:
                pass
        raise
    finally:
        for p in tmp_paths:
            p.unlink(missing_ok=True)
