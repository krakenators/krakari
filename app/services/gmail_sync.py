"""Incremental read-only `gmail-sync` ingestion pipe (Phase 3).

Safety & cost guarantees:
1. Deterministic 0-token pre-filter runs BEFORE any LLM call or OCR:
   - Opt-in Gmail label / query scope (default label: `Krakari`).
   - Drops newsletters (`List-Unsubscribe`, `Precedence: bulk|list`, `Auto-Submitted`).
   - Drops `CATEGORY_PROMOTIONS`, `CATEGORY_SOCIAL`, `CATEGORY_FORUMS` (when `drop_promotions=True`).
   - Drops OTP / 2FA / login-code emails.
   - Drops tiny inline signature/pixel images (< 15 KiB or `Content-Disposition: inline`).
   - Deduplicates strictly by `external_id = gmail:<message_id>`.
2. First run records ONLY the current Gmail `historyId` (zero historical backfill flood).
3. Hard daily ingest budget cap (`max_daily_ingests`, default 50/day) and per-sync cap (`15`).
4. Strips quoted reply chains & HTML boilerplate locally before ingestion.
5. Routes matching emails through Krakari's existing `ingest_note`, which automatically
   runs the Phase 5B Stage 1 PII Shield before any cloud LLM call.
6. Emits a lightweight `domain_events` outbox row (`capture.received`) in Postgres.
"""

from __future__ import annotations

import base64
import json
import logging
import re
from datetime import date, datetime, timezone
from typing import Any

import httpx

from app.db import get_conn
from app.schemas import NoteIngestRequest
from app.services.connectors import (
    _load_connector_row,
    _merge_config,
    get_valid_access_token,
    get_valid_access_token_by_id,
    update_connector_sync_cursor,
    update_connector_sync_cursor_by_id,
)
from app.services.google_connector import build_gmail_message_url
from app.services.ingest import ingest_note

logger = logging.getLogger(__name__)

GOOGLE_GMAIL_API = "https://gmail.googleapis.com/gmail/v1"
MAX_MESSAGES_PER_SYNC = 15
MIN_ATTACHMENT_BYTES = 15 * 1024  # Ignore < 15 KiB inline signature icons/pixels
MAX_EMAIL_BODY_CHARS = 16_000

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
) -> tuple[bool, str]:
    """Deterministic 0-token pre-filter. Returns `(skip, reason)`."""
    h = {k.lower(): (v or "").strip() for k, v in headers.items()}
    labels = {str(lbl).upper() for lbl in (label_ids or [])}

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
    return mime == "application/pdf" or mime.startswith(("image/", "text/"))


def _extract_headers_map(payload: dict[str, Any]) -> dict[str, str]:
    return {
        str(h.get("name") or ""): str(h.get("value") or "")
        for h in (payload.get("headers") or [])
    }


def _extract_plain_text(payload: dict[str, Any]) -> str:
    mime = str(payload.get("mimeType") or "").lower()
    data = (payload.get("body") or {}).get("data")
    if mime == "text/plain" and data:
        padded = data + "=" * (-len(data) % 4)
        return base64.urlsafe_b64decode(padded).decode("utf-8", errors="replace")
    parts_text: list[str] = []
    for part in payload.get("parts") or []:
        t = _extract_plain_text(part)
        if t:
            parts_text.append(t)
    return "\n\n".join(parts_text).strip()


def _already_ingested(external_id: str) -> bool:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT 1 FROM documents WHERE external_id = %s LIMIT 1",
            (external_id,),
        ).fetchone()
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

    if not force and not cfg.get("sync_enabled"):
        return {"ok": True, "skipped": "sync_disabled"}

    headers = {"Authorization": f"Bearer {access_token}"}
    now_iso = datetime.now(timezone.utc).isoformat()
    today_str = date.today().isoformat()

    # Daily ingest budget circuit breaker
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
                "last_skipped_count": 0,
                "last_error": None,
                "daily_ingest_date": today_str,
                "daily_ingest_count": daily_count,
                "initialized": True,
            }
        )
        _save_cursor(row, username, cursor)
        return {
            "ok": True,
            "initialized": True,
            "history_id": latest_history_id,
            "ingested": 0,
            "skipped": 0,
            "message": "Cursor initialized at latest Gmail state — future emails matching your filter will sync automatically.",
        }

    # Resolve optional Gmail label filter (default: "Krakari")
    label_name = str(cfg.get("gmail_label") or "").strip()
    label_id = _fetch_label_id(headers, label_name) if label_name else None
    custom_query = str(cfg.get("gmail_query") or "").strip()

    # Fetch incremental message IDs since prev_history_id
    hist_params: dict[str, Any] = {
        "startHistoryId": prev_history_id,
        "historyTypes": "messageAdded",
        "maxResults": MAX_MESSAGES_PER_SYNC,
    }
    if label_id:
        hist_params["labelId"] = label_id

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
        return {"ok": True, "reanchored": True, "history_id": latest_history_id, "ingested": 0, "skipped": 0}
    if hist_resp.status_code >= 400:
        err = f"Gmail history error (HTTP {hist_resp.status_code})"
        cursor["last_error"] = err
        cursor["last_checked_at"] = now_iso
        _save_cursor(row, username, cursor)
        return {"ok": False, "error": err}

    hist_data = hist_resp.json()
    seen_ids: set[str] = set()
    for entry in hist_data.get("history") or []:
        for added in entry.get("messagesAdded") or []:
            msg_meta = added.get("message") or {}
            mid = str(msg_meta.get("id") or "")
            if mid and mid not in seen_ids:
                seen_ids.add(mid)
                candidate_ids.append(mid)

    # Also support custom query checks for manual sync if label wasn't matched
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
    skipped = 0
    skip_reasons: dict[str, int] = {}
    default_vis = "private" if row_scope == "personal" else row_scope
    visibility = str(cfg.get("default_visibility") or default_vis)
    drop_promos = bool(cfg.get("drop_promotions", True))

    for mid in candidate_ids[:MAX_MESSAGES_PER_SYNC]:
        if daily_count >= max_daily:
            break
        ext_id = f"gmail:{mid}"
        if _already_ingested(ext_id):
            skipped += 1
            skip_reasons["duplicate"] = skip_reasons.get("duplicate", 0) + 1
            continue

        msg_resp = httpx.get(
            f"{GOOGLE_GMAIL_API}/users/me/messages/{mid}",
            headers=headers,
            params={"format": "full"},
            timeout=15.0,
            follow_redirects=False,
        )
        if msg_resp.status_code >= 400:
            skipped += 1
            continue

        msg_json = msg_resp.json()
        payload = msg_json.get("payload") or {}
        hdrs = _extract_headers_map(payload)
        labels = list(msg_json.get("labelIds") or [])

        skip, reason = should_skip_gmail_message(hdrs, labels, drop_promotions=drop_promos)
        if skip:
            skipped += 1
            skip_reasons[reason] = skip_reasons.get(reason, 0) + 1
            continue

        subject = hdrs.get("Subject") or "(No Subject)"
        sender = hdrs.get("From") or "Unknown Sender"
        msg_date = hdrs.get("Date") or ""
        body_text = strip_reply_quotes(_extract_plain_text(payload) or str(msg_json.get("snippet") or ""))
        if len(body_text.strip()) < 20:
            skipped += 1
            skip_reasons["empty_or_too_short"] = skip_reasons.get("empty_or_too_short", 0) + 1
            continue

        gmail_url = build_gmail_message_url(
            str(msg_json.get("threadId") or mid),
            row.get("account_email"),
        )
        note_text = f"Email from {sender}\nSubject: {subject}\nDate: {msg_date}\n\n{body_text}"
        res = ingest_note(
            NoteIngestRequest(
                title=f"Email: {subject[:120]}",
                text=note_text,
                visibility=visibility,  # type: ignore[arg-type]
                owner_user=username,
                external_source="gmail",
                external_id=ext_id,
                external_url=gmail_url,
            )
        )
        ingested += 1
        daily_count += 1
        _emit_domain_event(
            event_type="capture.received",
            aggregate_type="document",
            aggregate_id=str(getattr(res, "document_id", "")),
            owner_user=username,
            visibility=visibility,
            payload={"source": "gmail", "external_id": ext_id, "subject": subject[:120]},
        )

    new_hist = str(hist_data.get("historyId") or latest_history_id)
    cursor.update(
        {
            "history_id": new_hist,
            "last_synced_at": now_iso,
            "last_checked_at": now_iso,
            "last_ingested_count": ingested,
            "last_skipped_count": skipped,
            "last_skip_reasons": skip_reasons,
            "last_error": None,
            "daily_ingest_date": today_str,
            "daily_ingest_count": daily_count,
        }
    )
    _save_cursor(row, username, cursor)
    return {
        "ok": True,
        "history_id": new_hist,
        "ingested": ingested,
        "skipped": skipped,
        "skip_reasons": skip_reasons,
        "daily_count": daily_count,
        "max_daily": max_daily,
    }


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
