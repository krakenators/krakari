"""Non-blocking async Smart Capture queue & unified registry-driven domain router.

Enqueues multi-file chat uploads (store circulars, cookbook photos, receipts, PDFs)
into Garage S3 / BlobStore + Postgres `ingest_jobs` in < 300ms so the UI never blocks.

Both interactive OmniComposer uploads (`process_smart_capture`) and headless pipes
such as Gmail sync (`route_headless_capture`) share ONE generic `dispatch_capture()`
pipeline backed by `capture_domain_registry` (`app/registries.py`). Adding a future
workspace (`health`, `finance`, `research`) requires registering one `CaptureDomainSpec`
— zero `if/elif` changes here or in `input_classifier.py` / `gmail_sync.py`.
"""

from __future__ import annotations

import hashlib
import inspect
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
from app.registries import CaptureContext, CaptureOutcome, capture_domain_registry
from app.schemas import IngestResponse, NoteIngestRequest
from app.services.household import normalize_circle, resolve_domain_visibility
from app.services.ingest import enqueue_ingest_job, ingest_file_from_path, ingest_note, update_document_progress
from app.services.input_classifier import (
    ClassificationResult,
    classify_capture_input,
    ensure_builtin_capture_domains,
)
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


# ---------------------------------------------------------------------------
# Registered Capture Domain Handlers (`capture_domain_registry`)
# ---------------------------------------------------------------------------


def _handle_kitchen_deals_capture(ctx: CaptureContext) -> CaptureOutcome:
    """Domain handler for `kitchen_deals`: extract auto-expiring store deals & match alerts."""
    from app.services.kitchen_deals import ingest_circular_deals

    if ctx.progress_cb:
        ctx.progress_cb("extracting", {"message": "Detected store circular — extracting deals…", "percent": 50})

    upload_tuples: list[tuple[str, bytes, str]] = []
    try:
        for att in ctx.attachments[:6]:
            fp = Path(att["file_path"])
            if fp.is_file():
                upload_tuples.append(
                    (
                        str(att.get("filename") or fp.name),
                        fp.read_bytes(),
                        str(att.get("content_type") or "application/octet-stream"),
                    )
                )

        def _deals_progress(stage: str, detail: dict[str, Any]) -> None:
            if not ctx.progress_cb:
                return
            pct = detail.get("percent")
            if pct is None and stage == "ocr":
                done = int(detail.get("done") or 0)
                total = max(1, int(detail.get("total") or 1))
                pct = 45 + int(40 * (done / total))
            elif pct is None:
                pct = 40
            msg = detail.get("message") or "Processing store circular…"
            ctx.progress_cb(stage, {**detail, "message": f"Store circular: {msg}", "percent": min(95, int(pct))})

        circular_res = ingest_circular_deals(
            files=upload_tuples or None,
            raw_text="\n\n".join(p for p in (ctx.caption, ctx.text) if p) or None,
            visibility=ctx.visibility,
            current_user=ctx.owner_user,
            user_circles=ctx.user_circles,
            notify_matches=ctx.notify_deal_matches,
            progress_cb=_deals_progress if ctx.progress_cb else None,
        )
    finally:
        if ctx.cleanup_attachments:
            for att in ctx.attachments:
                fp_raw = att.get("file_path")
                if fp_raw:
                    try:
                        Path(fp_raw).unlink(missing_ok=True)
                    except OSError:
                        pass

    store_name = str(circular_res.get("store") or "Store")
    deal_count = int(circular_res.get("imported_count") or 0)
    valid_until = str(circular_res.get("valid_until") or "")
    all_expired = bool(circular_res.get("all_expired"))
    matches = list(circular_res.get("matches") or [])
    deals_preview = list(circular_res.get("deals") or [])

    expiry_note = (
        f"Note: printed dates ended **{valid_until}** — enable **Show expired** in Kitchen Deals to view them"
        if all_expired
        else f"auto-expires after **{valid_until}**, kept strictly out of main household records"
    )
    is_llm = getattr(ctx.classification, "method", None) == "llm"
    prefix = "Detected **Store Circular / Weekly Deals** — e" if is_llm else "E"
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
    spec = capture_domain_registry.get("kitchen_deals")
    if spec and spec.chat_cta_markdown:
        lines.append(f"\n{spec.chat_cta_markdown}")

    final_title = f"{store_name} Circular ({deal_count} deals)"
    summary = f"Extracted {deal_count} deals from {store_name}" + (f" (valid until {valid_until})" if valid_until else "")
    receipt_id = _record_headless_deals_receipt(
        title=final_title,
        summary=summary,
        owner_user=ctx.owner_user,
        visibility=ctx.visibility,
        external_source=ctx.external_source,
        external_id=ctx.external_id,
        external_url=ctx.external_url,
        metadata={
            "store": store_name,
            "imported_count": deal_count,
            "valid_until": valid_until,
            "match_count": len(matches),
            "classification_method": getattr(ctx.classification, "method", "unknown"),
        },
    )
    return CaptureOutcome(
        domain="kitchen_deals",
        visibility=ctx.visibility,
        document_id=receipt_id,
        title=final_title,
        summary=summary,
        category="kitchen_deals",
        attachments_queued=len(upload_tuples),
        chat_markdown="\n".join(lines),
        chat_tool_calls=["smart_capture", "ingest_circular_deals"],
        chat_metadata={
            "domain": "kitchen_deals",
            "smart_capture_status": "done",
            "store": store_name,
            "imported_count": deal_count,
            "match_count": len(matches),
            "all_expired": all_expired,
        },
        thread_title=f"{store_name} Weekly Deals",
        extra={
            "deals_imported": deal_count,
            "store": store_name,
            "match_count": len(matches),
            "all_expired": all_expired,
        },
    )


def _invoke_note_ingester(
    fn: Callable[..., Any],
    req: NoteIngestRequest,
    user_circles: list[str] | None,
) -> Any:
    """Invoke `ingest_note` with `user_circles` when supported (safe for 1-arg test doubles)."""
    try:
        sig = inspect.signature(fn)
        if "user_circles" in sig.parameters or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
        ):
            return fn(req, user_circles=user_circles)
    except (TypeError, ValueError):
        pass
    return fn(req)


def _serialize_capture_result(res: Any, *, fallback_title: str, fallback_category: str | None, domain: str, filename: str | None = None) -> dict[str, Any]:
    if hasattr(res, "model_dump"):
        data = res.model_dump(mode="json")
        if filename:
            data.setdefault("filename", filename)
        return data
    out: dict[str, Any] = {
        "document_id": str(getattr(res, "document_id", "") or "") or None,
        "title": getattr(res, "title", None) or fallback_title,
        "summary": getattr(res, "summary", None),
        "category": getattr(res, "category", None) or fallback_category,
        "domain": domain,
        "status": getattr(res, "status", "processed"),
        "deduplicated": bool(getattr(res, "deduplicated", False)),
        "chunks_created": int(getattr(res, "chunks_created", 0) or 0),
        "events_created": int(getattr(res, "events_created", 0) or 0),
    }
    if filename:
        out["filename"] = filename
    return out


def _handle_document_capture(ctx: CaptureContext) -> CaptureOutcome:
    """Generic default handler for document/attachment domains (`household`, `kitchen`, `health`, `finance`, ...)."""
    spec = capture_domain_registry.get(ctx.domain)
    effective_category = ctx.category or (spec.default_category if spec else None)
    run_note = ctx.note_ingester or ingest_note
    run_file = ctx.file_ingester or ingest_file_from_path
    domain_label = spec.label if spec else ctx.domain

    if ctx.progress_cb:
        n_files = len(ctx.attachments)
        ctx.progress_cb(
            "extracting",
            {"message": f"Indexing {n_files or 1} item(s) into {domain_label}…", "percent": 45},
        )

    doc_id: str | None = None
    parent_uuid: UUID | None = None
    captures: list[dict[str, Any]] = []
    total_chunks = 0
    total_events = 0

    # When no attachments are present OR when an external headless pipe supplies a parent email/note body,
    # ingest the parent note first so attachments link cleanly via `parent_document_id`.
    should_ingest_note = bool(ctx.text.strip()) and (not ctx.attachments or bool(ctx.external_source))
    if should_ingest_note:
        note_res = _invoke_note_ingester(
            run_note,
            NoteIngestRequest(
                title=ctx.title,
                text=ctx.text.strip(),
                doc_date=ctx.doc_date,
                ingested_by=ctx.owner_user,
                category=effective_category,
                entities=list(ctx.entities or []),
                tags=list(ctx.tags or []),
                metadata=dict(ctx.note_metadata or {}),
                visibility=ctx.visibility,  # type: ignore[arg-type]
                domain=ctx.domain,  # type: ignore[arg-type]
                owner_user=ctx.owner_user,
                external_source=ctx.external_source,
                external_id=ctx.external_id,
                external_url=ctx.external_url,
            ),
            ctx.user_circles,
        )
        doc_id = str(getattr(note_res, "document_id", "") or "") or None
        total_chunks += int(getattr(note_res, "chunks_created", 0) or 0)
        total_events += int(getattr(note_res, "events_created", 0) or 0)
        if doc_id:
            try:
                parent_uuid = UUID(doc_id)
            except ValueError:
                parent_uuid = None
        if not ctx.attachments:
            captures.append(
                _serialize_capture_result(
                    note_res,
                    fallback_title=ctx.title or "your note",
                    fallback_category=effective_category,
                    domain=ctx.domain,
                )
            )

    attachments_queued = 0
    is_multi = len(ctx.attachments) > 1
    for idx, att in enumerate(ctx.attachments):
        fp = Path(att["file_path"])
        filename = str(att.get("filename") or fp.name)[:180]
        mime = str(att.get("content_type") or "application/octet-stream").lower()
        is_image = mime.startswith("image/")
        size_bytes = int(att.get("size_bytes") or (fp.stat().st_size if fp.is_file() else 0))
        if att.get("title"):
            att_title: str | None = str(att["title"])
        elif not should_ingest_note and not is_multi:
            att_title = ctx.title or (ctx.text if (ctx.text and not is_image) else None)
        else:
            att_title = None
        if att.get("caption"):
            att_caption: str | None = str(att["caption"])
        elif not should_ingest_note:
            att_caption = (ctx.caption or ctx.text or None) if is_multi else (ctx.caption or (ctx.text if (ctx.text and is_image) else None))
        else:
            att_caption = ctx.caption or None
        att_ext_id = f"{ctx.external_id}:att:{idx}" if ctx.external_id else None
        try:
            f_res = run_file(
                file_path=fp,
                filename=filename,
                content_type=mime,
                content_hash=att.get("content_hash"),
                size_bytes=size_bytes,
                ingested_by=ctx.owner_user,
                title=att_title,
                caption=att_caption,
                category=effective_category,
                entities=ctx.entities,
                doc_date=ctx.doc_date,
                visibility=ctx.visibility,
                domain=ctx.domain,
                owner_user=ctx.owner_user,
                external_source=ctx.external_source,
                external_id=att_ext_id,
                external_url=ctx.external_url,
                parent_document_id=parent_uuid,
                priority=ctx.priority,
                cleanup_file=ctx.cleanup_attachments,
                user_circles=ctx.user_circles,
            )
            attachments_queued += 1
            f_doc_id = str(getattr(f_res, "document_id", "") or "") or None
            if not doc_id and f_doc_id:
                doc_id = f_doc_id
            total_chunks += int(getattr(f_res, "chunks_created", 0) or 0)
            total_events += int(getattr(f_res, "events_created", 0) or 0)
            captures.append(
                _serialize_capture_result(
                    f_res,
                    fallback_title=filename,
                    fallback_category=effective_category,
                    domain=ctx.domain,
                    filename=filename,
                )
            )
            if ctx.progress_cb:
                pct = 45 + int(50 * ((idx + 1) / max(1, len(ctx.attachments))))
                ctx.progress_cb(
                    "extracting",
                    {"message": f"Processed {idx + 1}/{len(ctx.attachments)} files…", "percent": pct},
                )
        except Exception:
            logger.warning("Failed to ingest attachment %s for %s", filename, ctx.external_id or ctx.title, exc_info=True)
            if ctx.cleanup_attachments:
                try:
                    fp.unlink(missing_ok=True)
                except OSError:
                    pass

    scope_note = (
        " (private to you)"
        if ctx.visibility == "private"
        else (f" ({ctx.visibility} circle)" if ctx.visibility != "household" else "")
    )
    queued_count = sum(1 for c in captures if c.get("status") in ("queued", "processing"))
    dedup_count = sum(1 for c in captures if c.get("deduplicated"))

    if spec and spec.chat_cta_markdown and ctx.domain != "household":
        summary_text = (
            f"Detected **{spec.label}** — saved **{len(captures) or 1} "
            f"file{'s' if len(captures) != 1 else ''}** into {spec.label}.\n\n{spec.chat_cta_markdown}"
        )
    elif len(captures) == 1 and not ctx.attachments:
        only_title = captures[0].get("title") or "your note"
        if dedup_count:
            summary_text = f"**{only_title}** is already saved in Krakari."
        else:
            summary_text = f"Saved **{only_title}** to Krakari{scope_note}."
    elif len(captures) == 1 and queued_count == 1:
        only_title = captures[0].get("title") or (ctx.attachments[0].get("filename") if ctx.attachments else "file")
        summary_text = (
            f"Uploaded **{only_title}** to Garage — processing and indexing it in the background. "
            "You can ask questions about it right here once it finishes."
        )
    elif len(captures) == 1 and dedup_count == 1:
        only_title = captures[0].get("title") or "file"
        summary_text = f"**{only_title}** is already saved in Krakari."
    elif len(captures) > 1 and queued_count == len(captures):
        summary_text = (
            f"Uploaded **{len(captures)} files** to Garage — processing and indexing them in the background. "
            "You can ask questions about them right here once they finish."
        )
    elif len(captures) > 1 and dedup_count == len(captures):
        summary_text = f"All **{len(captures)} files** are already saved in Krakari."
    elif len(captures) > 1 and queued_count > 0:
        summary_text = (
            f"Queued **{queued_count} of {len(captures)} files** for background processing"
            f"{f' ({dedup_count} already saved)' if dedup_count else ''}{scope_note}."
        )
    else:
        titles_list = ", ".join(f"**{c['title']}**" for c in captures[:4]) or f"**{ctx.title or 'Record'}**"
        summary_text = (
            f"Saved and indexed **{len(captures) or 1} file{'s' if len(captures) != 1 else ''}**: {titles_list}"
            + (f" ({total_events} timeline event{'s' if total_events != 1 else ''} extracted)." if total_events else ".")
        )

    done_title = (
        captures[0]["title"]
        if len(captures) == 1
        else (ctx.title or ctx.text or (f"{ctx.attachments[0]['filename']} (+{len(ctx.attachments) - 1} more)" if ctx.attachments else f"Saved {len(captures)} files"))
    )
    return CaptureOutcome(
        domain=ctx.domain,
        visibility=ctx.visibility,
        document_id=doc_id,
        title=str(done_title),
        summary=summary_text[:240],
        category=ctx.domain,
        chunks_created=total_chunks,
        events_created=total_events,
        attachments_queued=attachments_queued,
        captures=captures,
        chat_markdown=summary_text,
        chat_tool_calls=["smart_capture", "ingest_file"] if ctx.attachments else [],
        chat_metadata={
            "domain": ctx.domain,
            "smart_capture_status": "done",
            "captures": captures,
        },
        thread_title=str(done_title) if done_title else None,
    )


def _register_default_capture_handlers() -> None:
    ensure_builtin_capture_domains()
    capture_domain_registry.set_default_handler(_handle_document_capture)
    capture_domain_registry.register_handler("kitchen_deals", _handle_kitchen_deals_capture)


_register_default_capture_handlers()


# ---------------------------------------------------------------------------
# Unified Dispatcher (shared by OmniComposer worker & headless pipes)
# ---------------------------------------------------------------------------


def dispatch_capture(
    *,
    owner_user: str,
    visibility: str = "household",
    user_circles: list[str] | None = None,
    explicit_domain: str | None = None,
    category: str | None = None,
    title: str | None = None,
    caption: str | None = None,
    text: str | None = None,
    entities: list[str] | None = None,
    tags: list[str] | None = None,
    doc_date: datetime | None = None,
    attachments: list[dict[str, Any]] | None = None,
    external_source: str | None = None,
    external_id: str | None = None,
    external_url: str | None = None,
    priority: int = 2,
    cleanup_attachments: bool = True,
    allow_text_classification: bool = False,
    notify_deal_matches: bool = True,
    note_metadata: dict[str, Any] | None = None,
    progress_cb: Callable[[str, dict[str, Any]], None] | None = None,
    note_ingester: Callable[..., Any] | None = None,
    file_ingester: Callable[..., Any] | None = None,
) -> CaptureOutcome:
    """Classify, enforce Domain Access Policies, and dispatch through `capture_domain_registry`."""
    _register_default_capture_handlers()
    att_list = list(attachments or [])
    clean_text = (text or "").strip()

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
    target_domain = (classification.domain or "household").strip().lower()
    resolved_vis = resolve_domain_visibility(target_domain, visibility)

    ctx = CaptureContext(
        domain=target_domain,
        visibility=resolved_vis,
        owner_user=owner_user,
        user_circles=user_circles,
        classification=classification,
        title=title,
        caption=caption,
        text=clean_text,
        category=category,
        entities=entities,
        tags=list(tags or []),
        doc_date=doc_date,
        attachments=att_list,
        external_source=external_source,
        external_id=external_id,
        external_url=external_url,
        priority=priority,
        cleanup_attachments=cleanup_attachments,
        notify_deal_matches=notify_deal_matches,
        note_metadata=dict(note_metadata or {}),
        progress_cb=progress_cb,
        note_ingester=note_ingester,
        file_ingester=file_ingester,
    )
    outcome = capture_domain_registry.dispatch(target_domain, ctx)
    outcome.extra.setdefault("classification", classification)
    return outcome


def process_smart_capture(tracking_doc_id: UUID | str) -> IngestResponse:
    """Worker handler for `job_type='smart_capture'`: classify & route staged uploads via registry."""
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
            doc_date=doc_date,
            attachments=local_attachments,
            priority=1,
            cleanup_attachments=False,
            allow_text_classification=False,
            notify_deal_matches=True,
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
    """Headless entry point for non-chat pipes (Gmail sync, Drive, Share Sheet) via `dispatch_capture()`."""
    outcome = dispatch_capture(
        owner_user=owner_user,
        visibility=visibility,
        user_circles=user_circles,
        explicit_domain=explicit_domain,
        category=category,
        title=title,
        caption=caption,
        text=text,
        tags=tags,
        attachments=attachments,
        external_source=external_source,
        external_id=external_id,
        external_url=external_url,
        priority=priority,
        cleanup_attachments=True,
        allow_text_classification=allow_text_classification,
        notify_deal_matches=notify_deal_matches,
        note_ingester=note_ingester,
        file_ingester=file_ingester,
    )
    return {
        "ok": True,
        "domain": outcome.domain,
        "visibility": outcome.visibility,
        "classification": outcome.extra.get("classification"),
        "document_id": outcome.document_id,
        "attachments_queued": outcome.attachments_queued,
        **{k: v for k, v in outcome.extra.items() if k != "classification"},
    }
