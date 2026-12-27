"""Unified, domain-agnostic Capture Router (`dispatch_capture` & `route_headless_capture`).

This is the single auditable core behind ALL capture surfaces in Krakari:
  - Interactive OmniComposer async uploads (`app.services.smart_capture`)
  - Interactive chat verbatim notes & sync uploads (`app.services.chat.capture_in_thread`)
  - Headless ingest pipes (`app.services.gmail_sync`, future Google Drive / Share Sheet)

Domain-specific logic (e.g., `kitchen_deals` in `app/services/kitchen_deals.py`, or future
`health` / `finance` / `research` workspaces) registers its own `CaptureDomainSpec` and
optional handler into `capture_domain_registry` — zero domain `if/elif` branches live here.
"""

from __future__ import annotations

import inspect
import logging
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID

from app.registries import (
    CaptureContext,
    CaptureDomainSpec,
    CaptureOutcome,
    capture_domain_registry,
)
from app.services.household import resolve_domain_visibility
from app.services.ingest import ingest_file_from_path, ingest_note
from app.services.input_classifier import ClassificationResult, classify_capture_input
from app.schemas import NoteIngestRequest

logger = logging.getLogger(__name__)


# Core document-backed domains (specialized domains like `kitchen_deals` register in their own module).
_KITCHEN_RECIPE_SPEC = CaptureDomainSpec(
    domain="kitchen",
    label="Kitchen Recipe",
    description=(
        "A recipe card, cookbook page photo, recipe screenshot, or cooking instructions with "
        "an ingredients list and preparation steps."
    ),
    policy_domain="kitchen",
    default_category="recipe",
    classifier_rules=(
        "Cookbook pages, recipe cards, or cooking instructions with ingredients & directions -> `kitchen`.",
    ),
    chat_cta_markdown="[Open Recipes →](/kitchen?tab=recipes)",
)

_HOUSEHOLD_DEFAULT_SPEC = CaptureDomainSpec(
    domain="household",
    label="Household Record",
    description=(
        "Default for everything else: receipts, invoices, vet or doctor visits, medical labs, "
        "warranties, car maintenance, home repairs, school notices, insurance policies, or general notes."
    ),
    policy_domain="household",
    classifier_rules=(
        "When uncertain, choose `household` with lower confidence.",
    ),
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


def _serialize_capture_result(
    res: Any,
    *,
    fallback_title: str,
    fallback_category: str | None,
    domain: str,
    filename: str | None = None,
) -> dict[str, Any]:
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


def handle_document_capture(ctx: CaptureContext) -> CaptureOutcome:
    """Generic default capture handler for document/attachment domains (`household`, `kitchen`, `health`, `finance`, ...)."""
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
            att_caption = (
                (ctx.caption or ctx.text or None)
                if is_multi
                else (ctx.caption or (ctx.text if (ctx.text and is_image) else None))
            )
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
        else (
            ctx.title
            or ctx.text
            or (f"{ctx.attachments[0]['filename']} (+{len(ctx.attachments) - 1} more)" if ctx.attachments else f"Saved {len(captures)} files")
        )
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


def register_core_capture_domains(*, include_household_fallback: bool = True) -> None:
    """Register the default document handler and core document-backed domain specs."""
    capture_domain_registry.set_default_handler(handle_document_capture)
    if capture_domain_registry.get(_KITCHEN_RECIPE_SPEC.domain) is None:
        capture_domain_registry.register(_KITCHEN_RECIPE_SPEC)
    if include_household_fallback and capture_domain_registry.get(_HOUSEHOLD_DEFAULT_SPEC.domain) is None:
        capture_domain_registry.register(_HOUSEHOLD_DEFAULT_SPEC)


def _cleanup_attachment_paths(attachments: list[dict[str, Any]]) -> None:
    for att in attachments:
        fp_raw = att.get("file_path")
        if fp_raw:
            try:
                Path(fp_raw).unlink(missing_ok=True)
            except OSError:
                pass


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
    """Classify, enforce Domain Access Policies, and dispatch through `capture_domain_registry`.

    Guarantees temp-file cleanup via `finally` whenever `cleanup_attachments=True`, even if
    classification, policy enforcement, or a custom domain handler raises an exception.
    """
    from app.services.bootstrap import bootstrap_domain_plugins

    att_list = list(attachments or [])
    clean_text = (text or "").strip()

    try:
        bootstrap_domain_plugins()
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
    finally:
        if cleanup_attachments and att_list:
            _cleanup_attachment_paths(att_list)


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
    """Synchronous headless wrapper around `dispatch_capture()` for non-chat pipes (Gmail sync, Drive, Share Sheet)."""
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
