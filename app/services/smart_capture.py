"""Non-blocking async Smart Capture queue & worker job (`job_type = "smart_capture"`).

Enqueues multi-file chat uploads (store circulars, cookbook photos, receipts, PDFs)
into Garage S3 / BlobStore + Postgres `ingest_jobs` in < 300ms so the UI never blocks.
`krakari-worker` classifies and extracts in the background, updating both the
top-bar Activity Pill progress and the chat thread's assistant message in place.
"""

from __future__ import annotations

import hashlib
import json
import logging
import tempfile
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from app.config import get_settings
from app.db import get_conn
from app.schemas import IngestResponse, NoteIngestRequest
from app.services.household import normalize_circle, resolve_domain_visibility
from app.services.ingest import enqueue_ingest_job, ingest_file_from_path, ingest_note, update_document_progress
from app.services.input_classifier import ClassificationResult, classify_capture_input
from app.storage import get_storage

logger = logging.getLogger(__name__)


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
    """Stage uploaded files to BlobStore, create a queued `smart_capture` job & return immediately."""
    storage = get_storage()
    if not storage.enabled:
        raise RuntimeError("BlobStore is not enabled; cannot enqueue async smart_capture.")

    batch_id = uuid4().hex[:12]
    resolved_vis = normalize_circle(visibility, "household")
    clean_text = (text or "").strip()

    staged_files: list[dict[str, Any]] = []
    for att in effective_attachments:
        fp = Path(att["file_path"])
        fname = str(att.get("filename") or fp.name)
        ctype = str(att.get("content_type") or "application/octet-stream")
        chash = str(att.get("content_hash") or hashlib.sha256(fp.read_bytes()).hexdigest())
        size_bytes = int(att.get("size_bytes") or fp.stat().st_size)
        bucket, key = storage.upload_file_path(fp, fname, chash, content_type=ctype)
        staged_files.append(
            {
                "filename": fname,
                "content_type": ctype,
                "content_hash": chash,
                "size_bytes": size_bytes,
                "bucket": bucket,
                "s3_key": key,
            }
        )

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

    # Create user + placeholder assistant messages first so we can link assistant_message_id to the job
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

        # Create tracking document row in `smart_capture` domain (excluded from household Timeline/Library/RAG
        # but visible in the top-bar Upload Activity Pill and kept for review)
        job_payload = {
            "batch_id": batch_id,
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
        }
        tracking_hash = hashlib.sha256(f"smart_capture:{batch_id}:{uuid4().hex}".encode("utf-8")).hexdigest()
        first_ctype = (staged_files[0]["content_type"] if staged_files else "").lower()
        first_fname = (staged_files[0]["filename"] if staged_files else "").lower()
        if "pdf" in first_ctype or first_fname.endswith(".pdf"):
            tracking_source_type = "pdf"
        elif first_ctype.startswith("image/"):
            tracking_source_type = "photo"
        elif first_ctype.startswith("audio/"):
            tracking_source_type = "audio"
        else:
            tracking_source_type = "other"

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
                tracking_source_type,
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
    """Worker handler for `job_type='smart_capture'`: classify & route staged uploads."""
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
    owner_user = str(payload.get("owner_user") or get_settings().default_user)
    user_circles = payload.get("user_circles") or ["household"]
    visibility = str(payload.get("visibility") or "household")
    clean_text = str(payload.get("text") or "").strip()
    caption = payload.get("caption")
    title = payload.get("title")
    category = payload.get("category")
    entities = payload.get("entities") or None
    doc_date = datetime.fromisoformat(payload["doc_date"]) if payload.get("doc_date") else None
    explicit_domain = str(payload.get("explicit_domain") or "household")

    storage = get_storage()
    tmp_paths: list[Path] = []
    local_attachments: list[dict[str, Any]] = []

    update_document_progress(
        tracking_doc_id,
        "classifying",
        {"message": f"Classifying {len(staged_files)} uploaded file(s)…", "percent": 20},
        status="processing",
    )

    try:
        for sf in staged_files:
            suffix = Path(sf["filename"]).suffix or ".bin"
            with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
                tmp_path = Path(tmp.name)
            tmp_paths.append(tmp_path)
            storage.download_to_path(sf["bucket"], sf["s3_key"], tmp_path)
            local_attachments.append({**sf, "file_path": tmp_path})

        classification = classify_capture_input(
            explicit_domain=explicit_domain,
            category=category,
            visibility=visibility,
            title=title,
            caption=caption,
            text=clean_text,
            attachments=local_attachments,
        )

        # Route 1: Store Circular / Weekly Deals -> isolated `kitchen_deals`
        if classification.domain == "kitchen_deals":
            from app.services.kitchen_deals import ingest_circular_deals

            deals_vis = resolve_domain_visibility("kitchen_deals", visibility)

            update_document_progress(
                tracking_doc_id,
                "extracting",
                {"message": "Detected store circular — extracting deals…", "percent": 50},
                status="processing",
            )
            upload_tuples = [
                (
                    str(att["filename"]),
                    Path(att["file_path"]).read_bytes(),
                    str(att.get("content_type") or "application/octet-stream"),
                )
                for att in local_attachments[:6]
            ]
            def _circular_progress(stage: str, detail: dict[str, Any]) -> None:
                pct = detail.get("percent")
                if pct is None and stage == "ocr":
                    done = int(detail.get("done") or 0)
                    total = max(1, int(detail.get("total") or 1))
                    pct = 45 + int(40 * (done / total))
                elif pct is None:
                    pct = 40
                msg = detail.get("message") or "Processing store circular…"
                update_document_progress(
                    tracking_doc_id,
                    stage,
                    {**detail, "message": f"Store circular: {msg}", "percent": min(95, int(pct))},
                    status="processing",
                )

            circular_res = ingest_circular_deals(
                files=upload_tuples or None,
                raw_text="\n".join(p for p in (caption, clean_text) if p) or None,
                visibility=deals_vis,
                current_user=owner_user,
                user_circles=user_circles,
                notify_matches=True,
                progress_cb=_circular_progress,
            )
            store_name = circular_res["store"]
            deal_count = circular_res["imported_count"]
            valid_until = circular_res["valid_until"]
            all_expired = bool(circular_res.get("all_expired"))
            matches = circular_res.get("matches") or []
            deals_preview = circular_res.get("deals") or []

            expiry_note = (
                f"Note: printed dates ended **{valid_until}** — enable **Show expired** in Kitchen Deals to view them"
                if all_expired
                else f"auto-expires after **{valid_until}**, kept strictly out of main household records"
            )
            prefix = "Detected **Store Circular / Weekly Deals** — e" if classification.method == "llm" else "E"
            lines = [
                f"{prefix}xtracted **{deal_count} deal{'s' if deal_count != 1 else ''}** from **{store_name}** ({expiry_note})."
            ]
            if matches:
                lines.append("\n**Matches your shopping lists & low pantry items:**")
                for m in matches[:6]:
                    price = f" ({m['sale_price']})" if m.get("sale_price") else ""
                    reason = ", ".join(m.get("matched_reasons") or [])
                    lines.append(f"- **{m['item_name']}**{price} — {reason}")
            if deals_preview:
                lines.append("\n**Highlights:**")
                for d in deals_preview[:6]:
                    price = f" — {d['sale_price']}" if d.get("sale_price") else ""
                    lines.append(f"- {d['item_name']}{price}")
            lines.append("\n[Open Deals & Meal Plan →](/kitchen?tab=deals)")

            if assistant_msg_id:
                _update_chat_assistant_message(
                    assistant_msg_id,
                    content="\n".join(lines),
                    tool_calls=["smart_capture", "ingest_circular_deals"],
                    metadata={
                        "domain": "kitchen_deals",
                        "smart_capture_status": "done",
                        "store": store_name,
                        "imported_count": deal_count,
                        "match_count": len(matches),
                        "all_expired": all_expired,
                    },
                    thread_id=thread_id,
                    new_thread_title=f"{store_name} Weekly Deals",
                )

            final_title = f"{store_name} Circular ({deal_count} deals)"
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
                        final_title,
                        f"Extracted {deal_count} deals from {store_name} (valid until {valid_until})",
                        json.dumps({"message": f"Extracted {deal_count} deals from {store_name}", "percent": 100}),
                        str(tracking_doc_id),
                    ),
                )
                conn.commit()

            return IngestResponse(
                document_id=UUID(str(tracking_doc_id)),
                title=final_title,
                summary=f"Extracted {deal_count} deals from {store_name}",
                category="kitchen_deals",
                chunks_created=0,
                events_created=0,
                status="processed",
            )

        # Route 2: Kitchen Recipe (`kitchen`) or Standard Household / Future Domain Record
        target_domain = classification.domain or "household"
        resolved_vis = resolve_domain_visibility(target_domain, visibility)
        effective_category = "recipe" if target_domain == "kitchen" and not category else category
        update_document_progress(
            tracking_doc_id,
            "extracting",
            {
                "message": (
                    f"Detected recipe — importing {len(local_attachments)} file(s) into Recipes…"
                    if target_domain == "kitchen"
                    else f"Indexing {len(local_attachments)} file(s) into Household Library…"
                ),
                "percent": 45,
            },
            status="processing",
        )

        captures: list[dict[str, Any]] = []
        total_chunks = 0
        total_events = 0
        for idx, att in enumerate(local_attachments):
            res = ingest_file_from_path(
                file_path=Path(att["file_path"]),
                filename=str(att["filename"]),
                content_type=att.get("content_type"),
                content_hash=att.get("content_hash"),
                size_bytes=att.get("size_bytes"),
                title=title if len(local_attachments) == 1 else None,
                caption=caption or clean_text or None,
                category=effective_category,
                entities=entities,
                doc_date=doc_date,
                ingested_by=owner_user,
                owner_user=owner_user,
                visibility=resolved_vis,
                domain=target_domain,
                cleanup_file=False,
                user_circles=user_circles,
            )
            total_chunks += res.chunks_created
            total_events += res.events_created
            captures.append(
                {
                    "document_id": str(res.document_id),
                    "title": res.title,
                    "summary": res.summary,
                    "category": res.category,
                    "domain": target_domain,
                    "status": res.status,
                    "chunks_created": res.chunks_created,
                    "events_created": res.events_created,
                    "filename": att["filename"],
                }
            )
            pct = 45 + int(50 * ((idx + 1) / max(1, len(local_attachments))))
            update_document_progress(
                tracking_doc_id,
                "extracting",
                {"message": f"Processed {idx + 1}/{len(local_attachments)} files…", "percent": pct},
                status="processing",
            )

        if target_domain == "kitchen":
            summary_text = (
                f"Detected **Kitchen Recipe** — saved **{len(captures)} file{'s' if len(captures) != 1 else ''}** "
                "into your isolated Recipes Vault.\n\n[Open Recipes →](/kitchen?tab=recipes)"
            )
        else:
            titles_list = ", ".join(f"**{c['title']}**" for c in captures[:4])
            summary_text = (
                f"Saved and indexed **{len(captures)} file{'s' if len(captures) != 1 else ''}**: {titles_list}"
                + (f" ({total_events} timeline event{'s' if total_events != 1 else ''} extracted)." if total_events else ".")
            )

        if assistant_msg_id:
            _update_chat_assistant_message(
                assistant_msg_id,
                content=summary_text,
                tool_calls=["smart_capture", "ingest_file"],
                metadata={
                    "domain": target_domain,
                    "smart_capture_status": "done",
                    "captures": captures,
                },
                thread_id=thread_id,
                new_thread_title=captures[0]["title"] if captures else None,
            )

        done_title = captures[0]["title"] if len(captures) == 1 else f"Saved {len(captures)} files"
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
                    done_title,
                    summary_text[:240],
                    json.dumps({"message": f"Completed {len(captures)} file(s)", "percent": 100}),
                    str(tracking_doc_id),
                ),
            )
            conn.commit()

        return IngestResponse(
            document_id=UUID(str(tracking_doc_id)),
            title=done_title,
            summary=summary_text[:240],
            category=target_domain,
            chunks_created=total_chunks,
            events_created=total_events,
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


def _record_headless_deals_receipt(
    *,
    title: str,
    summary: str,
    owner_user: str,
    visibility: str,
    external_source: str | None,
    external_id: str | None,
    external_url: str | None,
    metadata: dict[str, Any],
) -> str | None:
    """Persist a lightweight processed `domain='kitchen_deals'` tracking row for idempotency."""
    if not external_id:
        return None
    try:
        content_hash = hashlib.sha256(f"{external_source or 'pipe'}:{external_id}".encode("utf-8")).hexdigest()
        with get_conn() as conn:
            row = conn.execute(
                """
                INSERT INTO documents (
                    source_type, title, summary, raw_text, content_hash,
                    ingested_by, category, visibility, domain, owner_user,
                    external_source, external_id, external_url, metadata,
                    status, progress_stage
                )
                VALUES (
                    'note', %s, %s, %s, %s,
                    %s, 'kitchen_deals', %s, 'kitchen_deals', %s,
                    %s, %s, %s, %s::jsonb,
                    'processed', 'done'
                )
                ON CONFLICT DO NOTHING
                RETURNING id
                """,
                (
                    title[:180],
                    summary[:300],
                    summary[:500],
                    content_hash,
                    owner_user,
                    visibility,
                    owner_user,
                    external_source,
                    external_id,
                    external_url,
                    json.dumps(metadata),
                ),
            ).fetchone()
            conn.commit()
            return str(row["id"]) if row else None
    except Exception:
        logger.debug("Could not persist kitchen_deals receipt row for %s", external_id, exc_info=True)
        return None


def route_headless_capture(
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
    priority: int = 2,
    allow_text_classification: bool = True,
    notify_deal_matches: bool = True,
    note_ingester: Callable[..., Any] | None = None,
    file_ingester: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Shared headless Smart-Capture Router for non-chat pipes (Gmail sync, Drive, Share Sheet).

    Classifies incoming content + attachments via `classify_capture_input()`, enforces configured
    Domain Access Policies (`resolve_domain_visibility()`), and dispatches to the right workspace
    (`kitchen_deals`, `kitchen` Recipes, `household`, or future `health`/`finance` domains)
    without creating chat threads in the sidebar.
    """
    att_list = list(attachments or [])
    clean_text = (text or "").strip()
    run_note = note_ingester or ingest_note
    run_file = file_ingester or ingest_file_from_path

    classification: ClassificationResult = classify_capture_input(
        explicit_domain=explicit_domain,
        category=category,
        visibility=visibility,
        title=title,
        caption=caption,
        text=clean_text,
        attachments=att_list,
        allow_text_classification=allow_text_classification,
    )
    target_domain = classification.domain or "household"
    resolved_vis = resolve_domain_visibility(target_domain, visibility)

    # Route 1: Store Circular / Weekly Deals -> isolated `kitchen_deals` (auto-expiring + list alerts)
    if target_domain == "kitchen_deals":
        from app.services.kitchen_deals import ingest_circular_deals

        upload_tuples: list[tuple[str, bytes, str]] = []
        try:
            for att in att_list[:6]:
                fp = Path(att["file_path"])
                if fp.is_file():
                    upload_tuples.append(
                        (
                            str(att.get("filename") or fp.name),
                            fp.read_bytes(),
                            str(att.get("content_type") or "application/octet-stream"),
                        )
                    )
            circular_res = ingest_circular_deals(
                files=upload_tuples or None,
                raw_text="\n\n".join(p for p in (caption, clean_text) if p) or None,
                visibility=resolved_vis,
                current_user=owner_user,
                user_circles=user_circles,
                notify_matches=notify_deal_matches,
            )
        finally:
            for att in att_list:
                fp_raw = att.get("file_path")
                if fp_raw:
                    try:
                        Path(fp_raw).unlink(missing_ok=True)
                    except OSError:
                        pass

        store_name = str(circular_res.get("store") or "Store")
        deal_count = int(circular_res.get("imported_count") or 0)
        valid_until = str(circular_res.get("valid_until") or "")
        matches = list(circular_res.get("matches") or [])
        summary = f"Extracted {deal_count} deals from {store_name}" + (f" (valid until {valid_until})" if valid_until else "")
        receipt_id = _record_headless_deals_receipt(
            title=f"{store_name} Circular ({deal_count} deals)",
            summary=summary,
            owner_user=owner_user,
            visibility=resolved_vis,
            external_source=external_source,
            external_id=external_id,
            external_url=external_url,
            metadata={
                "store": store_name,
                "imported_count": deal_count,
                "valid_until": valid_until,
                "match_count": len(matches),
                "classification_method": classification.method,
            },
        )
        return {
            "ok": True,
            "domain": "kitchen_deals",
            "visibility": resolved_vis,
            "classification": classification,
            "document_id": receipt_id,
            "deals_imported": deal_count,
            "store": store_name,
            "match_count": len(matches),
            "attachments_queued": len(upload_tuples),
        }

    # Route 2: Kitchen Recipe (`kitchen`) or Standard Household / Future Domain (`household`, `health`, `finance`, ...)
    effective_category = "recipe" if target_domain == "kitchen" and not category else category
    doc_id: str | None = None
    parent_uuid: UUID | None = None

    if clean_text:
        res = run_note(
            NoteIngestRequest(
                title=title,
                text=clean_text,
                category=effective_category,
                tags=list(tags or []),
                visibility=resolved_vis,  # type: ignore[arg-type]
                domain=target_domain,  # type: ignore[arg-type]
                owner_user=owner_user,
                external_source=external_source,
                external_id=external_id,
                external_url=external_url,
            )
        )
        doc_id = str(getattr(res, "document_id", "") or "") or None
        if doc_id:
            try:
                parent_uuid = UUID(doc_id)
            except ValueError:
                parent_uuid = None

    attachments_queued = 0
    for att_idx, att in enumerate(att_list):
        fp = Path(att["file_path"])
        filename = str(att.get("filename") or fp.name)[:180]
        mime = str(att.get("content_type") or "application/octet-stream").lower()
        size_bytes = int(att.get("size_bytes") or (fp.stat().st_size if fp.is_file() else 0))
        att_title = str(att.get("title") or (f"{filename} — {title[:80]}" if title else filename))
        att_caption = str(att.get("caption") or caption or "") or None
        att_ext_id = f"{external_id}:att:{att_idx}" if external_id else None
        try:
            f_res = run_file(
                file_path=fp,
                filename=filename,
                content_type=mime,
                size_bytes=size_bytes,
                ingested_by=owner_user,
                title=att_title,
                caption=att_caption,
                category=effective_category,
                visibility=resolved_vis,
                domain=target_domain,
                owner_user=owner_user,
                external_source=external_source,
                external_id=att_ext_id,
                external_url=external_url,
                parent_document_id=parent_uuid,
                priority=priority,
                cleanup_file=True,
                user_circles=user_circles,
            )
            attachments_queued += 1
            if not doc_id:
                doc_id = str(getattr(f_res, "document_id", "") or "") or None
        except Exception:
            logger.warning("Failed to ingest attachment %s for %s", filename, external_id or title, exc_info=True)
            try:
                fp.unlink(missing_ok=True)
            except OSError:
                pass

    return {
        "ok": True,
        "domain": target_domain,
        "visibility": resolved_vis,
        "classification": classification,
        "document_id": doc_id,
        "attachments_queued": attachments_queued,
    }
