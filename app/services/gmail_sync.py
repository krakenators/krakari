"""Incremental read-only `gmail-sync` ingestion pipe (Phase 3).

Safety & bloat-prevention guarantees:
1. Two-lane architecture configurable per account (`sync_mode`):
   - `label_and_review` (default): Labeled emails (`gmail_label`, e.g. `Krakari`) ALWAYS auto-ingest;
     unlabeled `INBOX` emails that pass the 0-token filter AND strict metadata-only relevance triage
     are queued in `gmail_sync_suggestions` for 1-tap Save / Dismiss (zero unapproved Vault bloat).
   - `label_and_auto`: Labeled emails + unlabeled `INBOX` emails passing the strict relevance triage
     auto-ingest directly (tagged `gmail-auto`).
   - `label_only`: Only ingest emails carrying `gmail_label`; fails CLOSED if that label doesn't exist.
2. Deterministic 0-token pre-filter runs BEFORE any LLM call or full-body download:
   - Always skips `DRAFT`, `SPAM`, `TRASH` (and skips `SENT` / non-`INBOX` for unlabeled triage).
   - Drops newsletters (`List-Unsubscribe`, `Precedence: bulk|list`, `Auto-Submitted`).
   - Drops `CATEGORY_PROMOTIONS`, `CATEGORY_SOCIAL`, `CATEGORY_FORUMS` (when `drop_promotions=True`).
   - Drops OTP / 2FA / login-code emails.
   - Drops tiny inline signature/pixel images (< 15 KiB or `Content-Disposition: inline`).
   - Deduplicates strictly by `external_id = gmail:<message_id>`.
3. Listens to both `messageAdded` AND `labelAdded` so manually labeling an email in Gmail syncs it.
4. First run records ONLY the current Gmail `historyId` (zero historical backfill flood).
5. Hard daily ingest/suggestion cap (`max_daily_ingests`, default 50/day) and per-sync cap (`15`).
6. Strips quoted reply chains & HTML boilerplate locally before ingestion, routes through `ingest_note`
   (Phase 5B Stage 1 PII Shield), and emits structured metadata-only sync logs (zero email content).
"""

from __future__ import annotations

import base64
import html as _html
import json
import logging
import re
import tempfile
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx

from app.config import get_settings
from app.db import get_conn
from app.llm import get_llm_client
from app.schemas import NoteIngestRequest
from app.services.capture_router import route_headless_capture
from app.services.connectors import (
    _merge_config,
    get_valid_access_token,
    get_valid_access_token_by_id,
    update_connector_sync_cursor,
    update_connector_sync_cursor_by_id,
)
from app.services.google_connector import (
    _account_display_label,
    _extract_gmail_parts,
    build_gmail_message_url,
)
from app.services.household import resolve_user_circles, shared_circles_for_sql
from app.services.ingest import ingest_file_from_path, ingest_note
from app.services.smart_capture import enqueue_headless_smart_capture
from app.storage import get_storage

logger = logging.getLogger(__name__)

GOOGLE_GMAIL_API = "https://gmail.googleapis.com/gmail/v1"
MAX_MESSAGES_PER_SYNC = 15
MIN_ATTACHMENT_BYTES = 15 * 1024  # Ignore < 15 KiB inline signature icons/pixels
MAX_ATTACHMENT_BYTES = 25 * 1024 * 1024  # Match Gmail's 25 MiB attachment cap
MAX_ATTACHMENTS_PER_EMAIL = 5
MAX_EMAIL_BODY_CHARS = 16_000

_SYSTEM_SKIP_LABELS = {"DRAFT", "SPAM", "TRASH"}
_PROMO_CATEGORIES = {"CATEGORY_PROMOTIONS", "CATEGORY_SOCIAL", "CATEGORY_FORUMS"}
_OTP_SUBJECT_RE = re.compile(
    r"(?i)\b(one[- ]time\s+(?:pin|code|passcode|password)|verification\s+code|"
    r"security\s+code|sign[- ]in\s+code|2fa\s+code|login\s+code|confirm\s+your\s+email)\b"
)
_QUOTE_HEADER_RE = re.compile(r"^On\s+.+wrote:\s*$", re.MULTILINE)


def strip_reply_quotes(text: str) -> str:
    """Trim quoted email reply chains (`> ...` and `On ... wrote:`) to save LLM tokens."""
    if not text:
        return ""
    lines = text.splitlines()
    kept: list[str] = []
    for line in lines:
        if line.strip().startswith(">"):
            continue
        if _QUOTE_HEADER_RE.match(line.strip()):
            break
        kept.append(line)
    cleaned = "\n".join(kept).strip()
    return re.sub(r"\n{3,}", "\n\n", cleaned)[:MAX_EMAIL_BODY_CHARS]


def should_skip_gmail_message(
    headers: dict[str, str],
    label_ids: list[str],
    *,
    drop_promotions: bool = True,
    skip_sent: bool = True,
) -> tuple[bool, str]:
    """Deterministic 0-token pre-filter. Returns `(skip, reason)`."""
    h = {k.lower(): (v or "").strip() for k, v in headers.items()}
    labels = {str(lbl).upper() for lbl in (label_ids or [])}

    if labels & _SYSTEM_SKIP_LABELS:
        matched = sorted(labels & _SYSTEM_SKIP_LABELS)[0].lower()
        return True, f"system_{matched}"
    if skip_sent and "SENT" in labels and "INBOX" not in labels:
        return True, "sent_mail"
    if drop_promotions and (labels & _PROMO_CATEGORIES):
        return True, "promo_or_social_category"
    if "LIST-UNSUBSCRIBE" in {k.upper() for k in h}:
        return True, "newsletter_list_unsubscribe"
    precedence = h.get("precedence", "").lower()
    if precedence in ("bulk", "list", "junk"):
        return True, f"precedence_{precedence}"
    auto_sub = h.get("auto-submitted", "").lower()
    if auto_sub and auto_sub != "no":
        return True, "auto_submitted"
    subject = h.get("subject", "")
    if subject and _OTP_SUBJECT_RE.search(subject):
        return True, "otp_or_login_code"
    return False, ""


def should_keep_attachment(part: dict[str, Any]) -> bool:
    """Keep real PDFs/images and drop tiny inline signature/tracking images."""
    filename = str(part.get("filename") or "").strip()
    if not filename:
        return False
    body = part.get("body") or {}
    size = int(body.get("size") or 0)
    mime = str(part.get("mimeType") or "").lower()
    headers = {
        str(x.get("name", "")).lower(): str(x.get("value", "")).lower()
        for x in (part.get("headers") or [])
    }
    if "inline" in headers.get("content-disposition", "") and size < MIN_ATTACHMENT_BYTES:
        return False
    if mime.startswith("image/") and size < MIN_ATTACHMENT_BYTES:
        return False
    if size > MAX_ATTACHMENT_BYTES:
        return False
    if mime == "application/pdf" or mime.startswith(("image/", "text/")):
        return True
    # Some mailers label PDFs or images as application/octet-stream
    return filename.lower().endswith((".pdf", ".png", ".jpg", ".jpeg", ".webp", ".txt", ".csv"))


def _collect_kept_attachments(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Recursively collect attachment MIME parts that pass `should_keep_attachment`."""
    found: list[dict[str, Any]] = []

    def _walk(node: dict[str, Any]) -> None:
        if len(found) >= MAX_ATTACHMENTS_PER_EMAIL:
            return
        if should_keep_attachment(node):
            found.append(node)
        for child in node.get("parts") or []:
            _walk(child)

    _walk(payload or {})
    return found


def _download_gmail_attachment_bytes(
    headers: dict[str, str],
    mid: str,
    part: dict[str, Any],
) -> bytes | None:
    body = part.get("body") or {}
    inline_data = body.get("data")
    raw_b64 = inline_data
    if not raw_b64:
        att_id = str(body.get("attachmentId") or "").strip()
        if not att_id:
            return None
        resp = httpx.get(
            f"{GOOGLE_GMAIL_API}/users/me/messages/{mid}/attachments/{att_id}",
            headers=headers,
            timeout=20.0,
            follow_redirects=False,
        )
        if resp.status_code >= 400:
            return None
        raw_b64 = resp.json().get("data")
    if not raw_b64:
        return None
    padded = str(raw_b64) + "=" * (-len(str(raw_b64)) % 4)
    decoded = base64.urlsafe_b64decode(padded)
    if len(decoded) > MAX_ATTACHMENT_BYTES:
        return None
    return decoded


def _extract_headers_map(payload: dict[str, Any]) -> dict[str, str]:
    return {
        str(h.get("name") or ""): str(h.get("value") or "")
        for h in (payload.get("headers") or [])
    }


def _extract_plain_text(payload: dict[str, Any]) -> str:
    plain_text, _, _ = _extract_gmail_parts(payload)
    if plain_text:
        return plain_text
    mime = str(payload.get("mimeType") or "").lower()
    data = (payload.get("body") or {}).get("data")
    if mime == "text/plain" and data:
        padded = data + "=" * (-len(data) % 4)
        return base64.urlsafe_b64decode(padded).decode("utf-8", errors="replace")
    return ""


def _already_ingested(external_id: str) -> bool:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT 1 FROM documents WHERE external_id = %s LIMIT 1",
            (external_id,),
        ).fetchone()
    return row is not None


def _already_suggested(
    external_id: str,
    owner_user: str,
    *,
    thread_id: str | None = None,
) -> bool:
    with get_conn() as conn:
        if thread_id:
            row = conn.execute(
                """
                SELECT 1 FROM gmail_sync_suggestions
                WHERE lower(owner_user) = lower(%s)
                  AND (external_id = %s OR thread_id = %s)
                LIMIT 1
                """,
                (owner_user, external_id, thread_id),
            ).fetchone()
        else:
            row = conn.execute(
                """
                SELECT 1 FROM gmail_sync_suggestions
                WHERE external_id = %s AND lower(owner_user) = lower(%s)
                LIMIT 1
                """,
                (external_id, owner_user),
            ).fetchone()
    return row is not None


def _insert_suggestion(
    *,
    connector_id: str | None,
    owner_user: str,
    visibility: str,
    account_email: str | None,
    account_label: str | None,
    message_id: str,
    thread_id: str,
    external_id: str,
    external_url: str,
    sender: str,
    subject: str,
    message_date: str,
    snippet: str,
    triage_category: str,
    triage_reason: str,
) -> bool:
    with get_conn() as conn:
        row = conn.execute(
            """
            INSERT INTO gmail_sync_suggestions (
                connector_id, owner_user, visibility, account_email, account_label,
                message_id, thread_id, external_id, external_url,
                sender, subject, message_date, snippet,
                triage_category, triage_reason, status
            )
            VALUES (
                %s::uuid, %s, %s, %s, %s,
                %s, %s, %s, %s,
                %s, %s, %s, %s,
                %s, %s, 'pending'
            )
            ON CONFLICT (external_id, lower(owner_user)) DO NOTHING
            RETURNING id
            """,
            (
                str(connector_id) if connector_id else None,
                owner_user,
                visibility,
                account_email,
                account_label,
                message_id,
                thread_id,
                external_id,
                external_url,
                sender[:240],
                subject[:240],
                message_date[:120],
                snippet[:500],
                triage_category[:32],
                triage_reason[:160],
            ),
        ).fetchone()
        conn.commit()
    return row is not None


def _emit_domain_event(
    *,
    event_type: str,
    aggregate_type: str,
    aggregate_id: str | None,
    owner_user: str,
    visibility: str,
    payload: dict[str, Any],
) -> None:
    try:
        with get_conn() as conn:
            conn.execute(
                """
                INSERT INTO domain_events (event_type, aggregate_type, aggregate_id, owner_user, visibility, payload)
                VALUES (%s, %s, %s, %s, %s, %s::jsonb)
                """,
                (event_type, aggregate_type, aggregate_id, owner_user, visibility, json.dumps(payload)),
            )
            conn.commit()
    except Exception:
        logger.debug("domain_events insert skipped", exc_info=True)


def _fetch_label_id(headers: dict[str, str], label_name: str) -> str | None:
    target = label_name.strip().lower()
    if not target:
        return None
    resp = httpx.get(
        f"{GOOGLE_GMAIL_API}/users/me/labels",
        headers=headers,
        timeout=10.0,
        follow_redirects=False,
    )
    if resp.status_code >= 400:
        return None
    for lbl in resp.json().get("labels") or []:
        if str(lbl.get("name") or "").strip().lower() == target:
            return str(lbl.get("id"))
    return None


def _save_cursor(row: dict[str, Any], username: str, cursor: dict[str, Any]) -> None:
    if row.get("id"):
        update_connector_sync_cursor_by_id(str(row["id"]), cursor)
    else:
        update_connector_sync_cursor(username, "google", cursor)


def _classify_email_relevance(sender: str, subject: str, snippet: str) -> dict[str, Any]:
    try:
        return get_llm_client().classify_email_relevance(
            sender=sender,
            subject=subject,
            snippet=snippet,
        )
    except Exception:
        logger.debug("Relevance classification error; failing closed", exc_info=True)
        return {"relevant": False, "category": "other", "reason": "classifier_error"}


def _ingest_gmail_full_message(
    *,
    headers: dict[str, str],
    mid: str,
    ext_id: str,
    row: dict[str, Any],
    username: str,
    visibility: str,
    tags: list[str] | None = None,
    sync_attachments: bool = True,
    user_circles: list[str] | None = None,
    defer_heavy_to_worker: bool = False,
    suggestion_id: str | None = None,
) -> tuple[bool, str | None, str]:
    """Fetch full Gmail message (+ real PDF/image attachments) and route through Smart Capture."""
    msg_resp = httpx.get(
        f"{GOOGLE_GMAIL_API}/users/me/messages/{mid}",
        headers=headers,
        params={"format": "full"},
        timeout=15.0,
        follow_redirects=False,
    )
    if msg_resp.status_code >= 400:
        return False, None, f"fetch_http_{msg_resp.status_code}"

    msg_json = msg_resp.json()
    payload = msg_json.get("payload") or {}
    hdrs = _extract_headers_map(payload)
    subject = hdrs.get("Subject") or "(No Subject)"
    sender = hdrs.get("From") or "Unknown Sender"
    msg_date = hdrs.get("Date") or ""
    snippet = _html.unescape(str(msg_json.get("snippet") or ""))
    body_text = strip_reply_quotes(_extract_plain_text(payload) or snippet)
    kept_attachments = _collect_kept_attachments(payload) if sync_attachments else []
    if len(body_text.strip()) < 20 and not kept_attachments:
        return False, None, "empty_or_too_short"

    gmail_url = build_gmail_message_url(
        str(msg_json.get("threadId") or mid),
        row.get("account_email"),
    )
    att_note = ""
    if kept_attachments:
        att_names = ", ".join(str(p.get("filename") or "attachment") for p in kept_attachments)
        att_note = f"\nAttachments: {att_names}"
    note_text = f"Email from {sender}\nSubject: {subject}\nDate: {msg_date}{att_note}\n\n{body_text or '(See attached file)'}"

    # Download kept attachments to temp files so the unified Smart-Capture classifier can inspect them
    staged_attachments: list[dict[str, Any]] = []
    for att_idx, part in enumerate(kept_attachments):
        filename = Path(str(part.get("filename") or f"attachment-{att_idx + 1}")).name[:180]
        mime = str(part.get("mimeType") or "application/octet-stream").lower()
        try:
            raw_bytes = _download_gmail_attachment_bytes(headers, mid, part)
            if not raw_bytes:
                continue
            suffix = Path(filename).suffix[:16]
            with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
                tmp.write(raw_bytes)
                tmp_path = Path(tmp.name)
            staged_attachments.append(
                {
                    "file_path": tmp_path,
                    "filename": filename,
                    "content_type": mime,
                    "size_bytes": len(raw_bytes),
                    "title": f"{filename} — {subject[:80]}",
                    "caption": f"Attachment from email '{subject[:120]}' sent by {sender} on {msg_date}",
                }
            )
        except Exception:
            logger.warning("Failed to download Gmail attachment %s for message %s", filename, mid, exc_info=True)

    resolved_circles = user_circles
    if resolved_circles is None:
        try:
            resolved_circles, _ = resolve_user_circles(username)
        except Exception:
            resolved_circles = ["household"]

    if (
        defer_heavy_to_worker
        and staged_attachments
        and get_settings().use_async_worker_queue
        and get_storage().enabled
    ):
        try:
            routed = enqueue_headless_smart_capture(
                owner_user=username,
                visibility=visibility,
                user_circles=resolved_circles,
                title=f"Email: {subject[:120]}",
                caption=f"Email '{subject[:120]}' from {sender}",
                text=note_text,
                tags=list(tags or []),
                attachments=staged_attachments,
                external_source="gmail",
                external_id=ext_id,
                external_url=gmail_url,
                priority=1,
                allow_text_classification=True,
                notify_deal_matches=True,
                suggestion_id=suggestion_id,
            )
        finally:
            for att in staged_attachments:
                try:
                    Path(att["file_path"]).unlink(missing_ok=True)
                except OSError:
                    pass
    else:
        routed = route_headless_capture(
            owner_user=username,
            visibility=visibility,
            user_circles=resolved_circles,
            title=f"Email: {subject[:120]}",
            caption=f"Email '{subject[:120]}' from {sender}",
            text=note_text,
            tags=list(tags or []),
            attachments=staged_attachments,
            external_source="gmail",
            external_id=ext_id,
            external_url=gmail_url,
            priority=2,
            allow_text_classification=True,
            notify_deal_matches=True,
            note_ingester=ingest_note,
            file_ingester=ingest_file_from_path,
        )
    doc_id = str(routed.get("document_id") or "")
    routed_domain = str(routed.get("domain") or "household")
    routed_vis = str(routed.get("visibility") or visibility)

    _emit_domain_event(
        event_type="capture.received",
        aggregate_type="document",
        aggregate_id=doc_id,
        owner_user=username,
        visibility=routed_vis,
        payload={
            "source": "gmail",
            "domain": routed_domain,
            "external_id": ext_id,
            "subject": subject[:120],
            "attachments": len(staged_attachments),
        },
    )
    return True, doc_id, ""


def sync_gmail_for_user(username: str, *, force: bool = False) -> dict[str, Any]:
    """Run one incremental read-only Gmail sync cycle for `username`'s personal Google connector."""
    token_pair = get_valid_access_token(username, "google")
    if not token_pair:
        return {"ok": False, "error": "Google account is not connected or needs reconnection."}
    access_token, row = token_pair
    return _sync_gmail_for_token_pair(access_token, row, fallback_username=username, force=force)


def sync_gmail_for_connector(connector_id: str, *, force: bool = False) -> dict[str, Any]:
    """Run one incremental read-only Gmail sync cycle for any personal or shared Google connector by UUID."""
    token_pair = get_valid_access_token_by_id(connector_id)
    if not token_pair:
        return {"ok": False, "error": "Google account is not connected or needs reconnection."}
    access_token, row = token_pair
    return _sync_gmail_for_token_pair(
        access_token,
        row,
        fallback_username=str(row.get("username") or "Household"),
        force=force,
    )


def _sync_gmail_for_token_pair(
    access_token: str,
    row: dict[str, Any],
    *,
    fallback_username: str,
    force: bool = False,
) -> dict[str, Any]:
    """Run one incremental read-only Gmail sync cycle for a resolved connector row."""
    username = str(row.get("username") or fallback_username)
    row_scope = str(row.get("scope") or "personal").strip().lower()
    cfg = _merge_config("google", row.get("config"), scope=row_scope)
    cursor = dict(row.get("sync_cursor") or {})
    acct_email = str(row.get("account_email") or username)
    acct_label = _account_display_label(row)

    if not force and not cfg.get("sync_enabled"):
        return {"ok": True, "skipped": "sync_disabled"}

    sync_mode = str(cfg.get("sync_mode") or "label_and_review").strip().lower()
    if sync_mode not in ("label_and_review", "label_and_auto", "label_only"):
        sync_mode = "label_and_review"

    headers = {"Authorization": f"Bearer {access_token}"}
    now_iso = datetime.now(timezone.utc).isoformat()
    today_str = date.today().isoformat()

    # Daily ingest/suggestion budget circuit breaker
    daily_count = int(cursor.get("daily_ingest_count") or 0) if cursor.get("daily_ingest_date") == today_str else 0
    max_daily = max(1, int(cfg.get("max_daily_ingests") or 50))
    if daily_count >= max_daily:
        cursor["last_error"] = f"Daily ingest cap reached ({daily_count}/{max_daily}). Resumes tomorrow."
        cursor["last_checked_at"] = now_iso
        _save_cursor(row, username, cursor)
        return {"ok": True, "skipped": "daily_cap_reached", "daily_count": daily_count, "max_daily": max_daily}

    # Fetch profile to get current historyId
    prof_resp = httpx.get(
        f"{GOOGLE_GMAIL_API}/users/me/profile",
        headers=headers,
        timeout=10.0,
        follow_redirects=False,
    )
    if prof_resp.status_code >= 400:
        err = f"Gmail profile error (HTTP {prof_resp.status_code})"
        cursor["last_error"] = err
        cursor["last_checked_at"] = now_iso
        _save_cursor(row, username, cursor)
        return {"ok": False, "error": err}

    latest_history_id = str(prof_resp.json().get("historyId") or "")
    prev_history_id = str(cursor.get("history_id") or "")

    # First-ever sync: anchor cursor at NOW so we never backfill thousands of old emails
    if not prev_history_id:
        cursor.update(
            {
                "history_id": latest_history_id,
                "last_synced_at": now_iso,
                "last_checked_at": now_iso,
                "last_ingested_count": 0,
                "last_suggested_count": 0,
                "last_skipped_count": 0,
                "last_error": None,
                "daily_ingest_date": today_str,
                "daily_ingest_count": daily_count,
                "initialized": True,
            }
        )
        _save_cursor(row, username, cursor)
        logger.info(
            "Gmail sync initialized account=%s scope=%s mode=%s history_id=%s",
            acct_email,
            row_scope,
            sync_mode,
            latest_history_id,
        )
        return {
            "ok": True,
            "initialized": True,
            "history_id": latest_history_id,
            "ingested": 0,
            "suggested": 0,
            "skipped": 0,
            "message": "Cursor initialized at latest Gmail state — future matching emails will sync automatically.",
        }

    # Resolve optional Gmail label filter (default: "Krakari")
    label_name = str(cfg.get("gmail_label") or "").strip()
    label_id = _fetch_label_id(headers, label_name) if label_name else None
    custom_query = str(cfg.get("gmail_query") or "").strip()

    # SAFETY FIX 1: Fail CLOSED in `label_only` mode if the configured label doesn't exist in Gmail
    if sync_mode == "label_only" and label_name and not label_id:
        err = f'Gmail label "{label_name}" not found. Create it in Gmail or switch Sync Mode.'
        cursor["last_checked_at"] = now_iso
        cursor["last_error"] = err
        _save_cursor(row, username, cursor)
        logger.info(
            "Gmail sync skipped account=%s scope=%s mode=%s reason=label_not_found label=%s",
            acct_email,
            row_scope,
            sync_mode,
            label_name,
        )
        return {
            "ok": True,
            "skipped": "label_not_found",
            "ingested": 0,
            "suggested": 0,
            "message": err,
        }

    # Fetch incremental message IDs since prev_history_id (both messageAdded & labelAdded)
    hist_params: list[tuple[str, str]] = [
        ("startHistoryId", prev_history_id),
        ("historyTypes", "messageAdded"),
        ("historyTypes", "labelAdded"),
        ("maxResults", str(MAX_MESSAGES_PER_SYNC)),
    ]
    if sync_mode == "label_only" and label_id:
        hist_params.append(("labelId", label_id))

    candidate_ids: list[str] = []
    hist_resp = httpx.get(
        f"{GOOGLE_GMAIL_API}/users/me/history",
        headers=headers,
        params=hist_params,
        timeout=15.0,
        follow_redirects=False,
    )
    if hist_resp.status_code == 404:
        # History ID expired (older than ~7 days) — re-anchor cleanly at latest
        cursor["history_id"] = latest_history_id
        cursor["last_checked_at"] = now_iso
        cursor["last_error"] = "Gmail history cursor expired; re-anchored at latest state."
        _save_cursor(row, username, cursor)
        return {"ok": True, "reanchored": True, "history_id": latest_history_id, "ingested": 0, "suggested": 0, "skipped": 0}
    if hist_resp.status_code >= 400:
        err = f"Gmail history error (HTTP {hist_resp.status_code})"
        cursor["last_error"] = err
        cursor["last_checked_at"] = now_iso
        _save_cursor(row, username, cursor)
        return {"ok": False, "error": err}

    hist_data = hist_resp.json()
    seen_ids: set[str] = set()
    for entry in hist_data.get("history") or []:
        for bucket in ("messagesAdded", "labelsAdded"):
            for item in entry.get(bucket) or []:
                msg_meta = item.get("message") or {}
                mid = str(msg_meta.get("id") or "")
                if mid and mid not in seen_ids:
                    seen_ids.add(mid)
                    candidate_ids.append(mid)

    # Also support custom query checks for manual sync if history had no hits
    if custom_query and not candidate_ids and force:
        list_resp = httpx.get(
            f"{GOOGLE_GMAIL_API}/users/me/messages",
            headers=headers,
            params={"q": custom_query, "maxResults": min(5, MAX_MESSAGES_PER_SYNC)},
            timeout=15.0,
            follow_redirects=False,
        )
        if list_resp.status_code == 200:
            for m in list_resp.json().get("messages") or []:
                mid = str(m.get("id") or "")
                if mid and mid not in seen_ids:
                    seen_ids.add(mid)
                    candidate_ids.append(mid)

    ingested = 0
    suggested = 0
    skipped = 0
    skip_reasons: dict[str, int] = {}
    seen_threads_in_batch: set[str] = set()
    default_vis = "private" if row_scope == "personal" else row_scope
    visibility = str(cfg.get("default_visibility") or default_vis)
    drop_promos = bool(cfg.get("drop_promotions", True))
    sync_attachments = bool(cfg.get("sync_attachments", True))

    def _bump_skip(reason_key: str) -> None:
        nonlocal skipped
        skipped += 1
        skip_reasons[reason_key] = skip_reasons.get(reason_key, 0) + 1

    for mid in candidate_ids[:MAX_MESSAGES_PER_SYNC]:
        if daily_count >= max_daily:
            break
        ext_id = f"gmail:{mid}"
        if _already_ingested(ext_id):
            _bump_skip("duplicate")
            continue

        # Lightweight metadata-only fetch first so dropped / review-only emails never download bodies
        meta_resp = httpx.get(
            f"{GOOGLE_GMAIL_API}/users/me/messages/{mid}",
            headers=headers,
            params={
                "format": "metadata",
                "metadataHeaders": [
                    "From",
                    "Subject",
                    "Date",
                    "List-Unsubscribe",
                    "Precedence",
                    "Auto-Submitted",
                ],
            },
            timeout=12.0,
            follow_redirects=False,
        )
        if meta_resp.status_code >= 400:
            _bump_skip(f"meta_http_{meta_resp.status_code}")
            continue

        meta_json = meta_resp.json()
        payload = meta_json.get("payload") or {}
        hdrs = _extract_headers_map(payload)
        labels = list(meta_json.get("labelIds") or [])
        labels_upper = {str(lbl).upper() for lbl in labels}
        thread_id = str(meta_json.get("threadId") or mid)

        is_vip_labeled = bool(label_id and label_id in labels)

        # Lane 1: Explicitly labeled with user's configured Gmail label -> guaranteed auto-ingest
        # (still protects against DRAFT / SPAM / TRASH)
        if is_vip_labeled:
            if labels_upper & _SYSTEM_SKIP_LABELS:
                matched = sorted(labels_upper & _SYSTEM_SKIP_LABELS)[0].lower()
                _bump_skip(f"system_{matched}")
                continue
            ok, _, fail_reason = _ingest_gmail_full_message(
                headers=headers,
                mid=mid,
                ext_id=ext_id,
                row=row,
                username=username,
                visibility=visibility,
                tags=["gmail-labeled"],
                sync_attachments=sync_attachments,
            )
            if ok:
                ingested += 1
                daily_count += 1
                seen_threads_in_batch.add(thread_id)
            else:
                _bump_skip(fail_reason or "ingest_skipped")
            continue

        # In `label_only` mode, ignore anything not carrying the configured label
        if sync_mode == "label_only" and label_name:
            _bump_skip("not_labeled")
            continue

        # Lane 2: Unlabeled email -> must be in INBOX and survive deterministic 0-token filter
        if "INBOX" not in labels_upper:
            _bump_skip("not_in_inbox")
            continue

        skip, reason = should_skip_gmail_message(
            hdrs,
            labels,
            drop_promotions=drop_promos,
            skip_sent=True,
        )
        if skip:
            _bump_skip(reason)
            continue

        subject = hdrs.get("Subject") or "(No Subject)"
        sender = hdrs.get("From") or "Unknown Sender"
        msg_date = hdrs.get("Date") or ""
        snippet = _html.unescape(str(meta_json.get("snippet") or ""))

        if thread_id in seen_threads_in_batch:
            _bump_skip("duplicate_thread")
            continue

        if sync_mode == "label_and_review" and _already_suggested(ext_id, username, thread_id=thread_id):
            _bump_skip("already_suggested")
            continue

        # Strict metadata-only (~100 token) household relevance gate
        triage = _classify_email_relevance(sender, subject, snippet)
        if not triage.get("relevant"):
            _bump_skip("triage_irrelevant")
            continue

        triage_cat = str(triage.get("category") or "other")
        triage_reason = str(triage.get("reason") or "Household-relevant email")

        if sync_mode == "label_and_auto":
            ok, _, fail_reason = _ingest_gmail_full_message(
                headers=headers,
                mid=mid,
                ext_id=ext_id,
                row=row,
                username=username,
                visibility=visibility,
                tags=["gmail-auto", triage_cat],
                sync_attachments=sync_attachments,
            )
            if ok:
                ingested += 1
                daily_count += 1
                seen_threads_in_batch.add(thread_id)
            else:
                _bump_skip(fail_reason or "ingest_skipped")
        else:
            # Default: `label_and_review` -> store lightweight 1-tap suggestion (no body stored!)
            gmail_url = build_gmail_message_url(thread_id, row.get("account_email"))
            inserted = _insert_suggestion(
                connector_id=str(row["id"]) if row.get("id") else None,
                owner_user=username,
                visibility=visibility,
                account_email=row.get("account_email"),
                account_label=acct_label,
                message_id=mid,
                thread_id=thread_id,
                external_id=ext_id,
                external_url=gmail_url,
                sender=sender,
                subject=subject,
                message_date=msg_date,
                snippet=snippet,
                triage_category=triage_cat,
                triage_reason=triage_reason,
            )
            if inserted:
                suggested += 1
                daily_count += 1
                seen_threads_in_batch.add(thread_id)
            else:
                _bump_skip("already_suggested")

    new_hist = str(hist_data.get("historyId") or latest_history_id)
    cursor.update(
        {
            "history_id": new_hist,
            "last_synced_at": now_iso,
            "last_checked_at": now_iso,
            "last_ingested_count": ingested,
            "last_suggested_count": suggested,
            "last_skipped_count": skipped,
            "last_skip_reasons": skip_reasons,
            "last_error": None,
            "daily_ingest_date": today_str,
            "daily_ingest_count": daily_count,
        }
    )
    _save_cursor(row, username, cursor)
    logger.info(
        "Gmail sync account=%s scope=%s mode=%s ingested=%d suggested=%d skipped=%d daily=%d/%d reasons=%s",
        acct_email,
        row_scope,
        sync_mode,
        ingested,
        suggested,
        skipped,
        daily_count,
        max_daily,
        json.dumps(skip_reasons, sort_keys=True),
    )
    return {
        "ok": True,
        "history_id": new_hist,
        "mode": sync_mode,
        "ingested": ingested,
        "suggested": suggested,
        "skipped": skipped,
        "skip_reasons": skip_reasons,
        "daily_count": daily_count,
        "max_daily": max_daily,
    }


# ---------------------------------------------------------------------------
# 1-Tap Review Queue (list / save / dismiss pending Gmail sync suggestions)
# ---------------------------------------------------------------------------


def list_pending_gmail_suggestions(
    username: str | None,
    *,
    user_circles: list[str] | None = None,
    limit: int = 12,
) -> list[dict[str, Any]]:
    """Return pending 1-tap Gmail suggestions visible to `username` and their circles."""
    if not username:
        return []
    allowed_circles = shared_circles_for_sql(user_circles)
    lim = max(1, min(int(limit or 12), 50))
    try:
        with get_conn() as conn:
            rows = conn.execute(
                """
                SELECT id, connector_id, owner_user, visibility, account_email, account_label,
                       message_id, thread_id, external_id, external_url,
                       sender, subject, message_date, snippet,
                       triage_category, triage_reason, status, created_at
                FROM gmail_sync_suggestions
                WHERE status = 'pending'
                  AND (
                      visibility = 'household'
                      OR lower(owner_user) = lower(%s)
                      OR visibility = ANY(%s)
                  )
                ORDER BY created_at DESC
                LIMIT %s
                """,
                (username, allowed_circles, lim),
            ).fetchall()
    except Exception:
        logger.debug("gmail_sync_suggestions query unavailable", exc_info=True)
        return []

    out: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str]] = set()
    for r in rows:
        acct_key = str(r.get("account_email") or r["owner_user"] or "").strip().lower()
        dedupe_ref = str(r.get("thread_id") or r["external_id"] or r["id"]).strip()
        key = (acct_key, dedupe_ref)
        if key in seen_keys:
            continue
        seen_keys.add(key)
        out.append(
            {
                "id": str(r["id"]),
                "connector_id": str(r["connector_id"]) if r.get("connector_id") else None,
                "owner_user": r["owner_user"],
                "visibility": r["visibility"],
                "account_email": r.get("account_email"),
                "account_label": r.get("account_label"),
                "message_id": r["message_id"],
                "thread_id": r.get("thread_id"),
                "external_url": r.get("external_url"),
                "sender": r.get("sender") or "",
                "subject": r.get("subject") or "(No Subject)",
                "message_date": r.get("message_date") or "",
                "snippet": r.get("snippet") or "",
                "triage_category": r.get("triage_category") or "other",
                "triage_reason": r.get("triage_reason") or "",
                "status": r["status"],
                "created_at": r["created_at"].isoformat() if isinstance(r.get("created_at"), datetime) else None,
            }
        )
    return out


def _load_accessible_suggestion(
    suggestion_id: str,
    username: str,
    user_circles: list[str] | None = None,
) -> dict[str, Any] | None:
    allowed_circles = shared_circles_for_sql(user_circles)
    with get_conn() as conn:
        row = conn.execute(
            """
            SELECT id, connector_id, owner_user, visibility, account_email, account_label,
                   message_id, thread_id, external_id, external_url,
                   sender, subject, message_date, snippet,
                   triage_category, triage_reason, status, document_id
            FROM gmail_sync_suggestions
            WHERE id = %s::uuid
              AND (
                  visibility = 'household'
                  OR lower(owner_user) = lower(%s)
                  OR visibility = ANY(%s)
              )
            LIMIT 1
            """,
            (str(suggestion_id), username, allowed_circles),
        ).fetchone()
    return dict(row) if row else None


def approve_gmail_suggestion(
    suggestion_id: str,
    *,
    username: str,
    user_circles: list[str] | None = None,
) -> dict[str, Any]:
    """Approve a pending Gmail suggestion: fetch full email live and ingest into Vault."""
    sug = _load_accessible_suggestion(suggestion_id, username, user_circles)
    if not sug:
        raise ValueError("Gmail suggestion not found.")
    if sug["status"] == "saved" and sug.get("document_id"):
        return {"ok": True, "already_saved": True, "document_id": str(sug["document_id"]), "subject": sug["subject"]}

    token_pair = None
    if sug.get("connector_id"):
        token_pair = get_valid_access_token_by_id(str(sug["connector_id"]))
    if not token_pair:
        token_pair = get_valid_access_token(sug["owner_user"], "google")
    if not token_pair:
        raise ValueError("Connected Google account is unavailable or needs reconnection.")

    access_token, row = token_pair
    row_scope = str(row.get("scope") or "personal").strip().lower()
    cfg = _merge_config("google", row.get("config"), scope=row_scope)
    headers = {"Authorization": f"Bearer {access_token}"}
    tags = ["gmail-triaged"]
    if sug.get("triage_category") and sug["triage_category"] != "other":
        tags.append(str(sug["triage_category"]))

    ok, doc_id, fail_reason = _ingest_gmail_full_message(
        headers=headers,
        mid=str(sug["message_id"]),
        ext_id=str(sug["external_id"]),
        row=row,
        username=username,
        visibility=str(sug["visibility"] or "private"),
        tags=tags,
        sync_attachments=bool(cfg.get("sync_attachments", True)),
        user_circles=user_circles,
        defer_heavy_to_worker=True,
        suggestion_id=str(suggestion_id),
    )
    if not ok:
        raise ValueError(f"Could not save email from Gmail ({fail_reason or 'unavailable'}).")

    with get_conn() as conn:
        conn.execute(
            """
            UPDATE gmail_sync_suggestions
            SET status = 'saved',
                document_id = %s::uuid,
                acted_by = %s,
                acted_at = now()
            WHERE id = %s::uuid
               OR (
                   status = 'pending'
                   AND thread_id IS NOT NULL
                   AND thread_id = %s
                   AND lower(owner_user) = lower(%s)
               )
            """,
            (doc_id or None, username, str(suggestion_id), sug.get("thread_id"), sug["owner_user"]),
        )
        conn.commit()
    return {"ok": True, "document_id": doc_id, "subject": sug["subject"]}


def dismiss_gmail_suggestion(
    suggestion_id: str,
    *,
    username: str,
    user_circles: list[str] | None = None,
) -> dict[str, Any]:
    """Dismiss a pending Gmail suggestion (and any duplicate sibling messages in the same thread)."""
    sug = _load_accessible_suggestion(suggestion_id, username, user_circles)
    if not sug:
        raise ValueError("Gmail suggestion not found.")
    with get_conn() as conn:
        conn.execute(
            """
            UPDATE gmail_sync_suggestions
            SET status = 'dismissed',
                acted_by = %s,
                acted_at = now()
            WHERE id = %s::uuid
               OR (
                   status = 'pending'
                   AND thread_id IS NOT NULL
                   AND thread_id = %s
                   AND lower(owner_user) = lower(%s)
               )
            """,
            (username, str(suggestion_id), sug.get("thread_id"), sug["owner_user"]),
        )
        conn.commit()
    return {"ok": True, "dismissed": True}


def dismiss_all_pending_gmail_suggestions(
    *,
    username: str,
    user_circles: list[str] | None = None,
) -> dict[str, Any]:
    """Dismiss all currently pending Gmail suggestions visible to `username`."""
    allowed_circles = shared_circles_for_sql(user_circles)
    with get_conn() as conn:
        rows = conn.execute(
            """
            UPDATE gmail_sync_suggestions
            SET status = 'dismissed',
                acted_by = %s,
                acted_at = now()
            WHERE status = 'pending'
              AND (
                  visibility = 'household'
                  OR lower(owner_user) = lower(%s)
                  OR visibility = ANY(%s)
              )
            RETURNING id
            """,
            (username, username, allowed_circles),
        ).fetchall()
        conn.commit()
    return {"ok": True, "dismissed_count": len(rows)}


def process_due_connector_syncs(now_utc: datetime | None = None) -> dict[str, int]:
    """Periodic worker hook: run incremental syncs for enabled personal & shared `user_connectors`."""
    now = now_utc or datetime.now(timezone.utc)
    synced = 0
    errors = 0
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT id, username, provider, scope, config, sync_cursor
            FROM user_connectors
            WHERE status = 'connected' AND provider = 'google'
            """
        ).fetchall()

    for r in rows:
        row_scope = str(r.get("scope") or "personal").lower()
        cfg = _merge_config(str(r["provider"]), r.get("config"), scope=row_scope)
        if not cfg.get("sync_enabled"):
            continue
        interval_min = max(5, int(cfg.get("poll_interval_minutes") or 15))
        cursor = dict(r.get("sync_cursor") or {})
        last_checked = cursor.get("last_checked_at")
        if last_checked:
            try:
                last_dt = datetime.fromisoformat(str(last_checked).replace("Z", "+00:00"))
                if (now - last_dt).total_seconds() < interval_min * 60:
                    continue
            except ValueError:
                pass
        try:
            res = (
                sync_gmail_for_connector(str(r["id"]), force=False)
                if r.get("id")
                else sync_gmail_for_user(str(r["username"]), force=False)
            )
            if res.get("ok"):
                synced += 1
            else:
                errors += 1
        except Exception:
            errors += 1
            logger.exception("Connector sync failed for %s (%s)", r["username"], r["provider"])
    return {"synced": synced, "errors": errors}
