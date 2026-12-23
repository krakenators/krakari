"""Per-user Daily Digest & real-time reminder notification engine.

Supports three pluggable delivery channels (mix-and-match per household member):
  1. Self-hosted ntfy push (`NTFY_BASE_URL`, with one-tap HTTP action buttons)
  2. HTML + plain-text Email via SMTP (`SMTP_HOST` / `SMTP_PORT` / `SMTP_USERNAME` / `SMTP_PASSWORD`)
  3. Native PWA Web Push via VAPID (`VAPID_PUBLIC_KEY` / `VAPID_PRIVATE_KEY` + `pywebpush`)

Includes HMAC-SHA256 signed one-tap action tokens so household members can tap
"I finished the raspberries" or "Mark task done" straight from an email or push notification.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import html
import json
import logging
import smtplib
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from email.message import EmailMessage
from typing import Any, Protocol
from urllib.parse import quote, urlparse
from zoneinfo import ZoneInfo

import httpx

from app.config import get_settings
from app.db import get_conn
from app.services.app_settings import get_or_create_action_secret, get_or_create_vapid_keys
from app.services.household import list_household_members, resolve_user_circles
from app.services.insights import get_insights

logger = logging.getLogger(__name__)

VALID_DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_WEEKDAY_KEYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


# ---------------------------------------------------------------------------
# Signed One-Tap Action Tokens (HMAC-SHA256)
# ---------------------------------------------------------------------------


def _action_signing_key() -> bytes:
    return get_or_create_action_secret().encode("utf-8")


def create_action_token(
    *,
    username: str,
    action: str,
    target_id: str,
    ttl_hours: int = 72,
) -> str:
    payload = {
        "u": username.strip(),
        "a": action.strip(),
        "id": str(target_id),
        "exp": int(time.time()) + max(1, int(ttl_hours)) * 3600,
    }
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    body_b64 = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    sig = hmac.new(_action_signing_key(), body_b64.encode("ascii"), hashlib.sha256).digest()
    sig_b64 = base64.urlsafe_b64encode(sig).decode("ascii").rstrip("=")
    return f"{body_b64}.{sig_b64}"


def verify_action_token(token: str) -> dict[str, Any] | None:
    if not token or "." not in token:
        return None
    parts = token.split(".", 1)
    if len(parts) != 2:
        return None
    body_b64, sig_b64 = parts
    expected_sig = hmac.new(_action_signing_key(), body_b64.encode("ascii"), hashlib.sha256).digest()
    expected_b64 = base64.urlsafe_b64encode(expected_sig).decode("ascii").rstrip("=")
    if not hmac.compare_digest(sig_b64, expected_b64):
        return None
    try:
        padded = body_b64 + "=" * (-len(body_b64) % 4)
        data = json.loads(base64.urlsafe_b64decode(padded).decode("utf-8"))
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    if int(data.get("exp", 0)) < int(time.time()):
        return None
    if not data.get("u") or not data.get("a") or not data.get("id"):
        return None
    return data


def build_action_url(username: str, action: str, target_id: str) -> str | None:
    base = (get_settings().public_base_url or "").strip().rstrip("/")
    if not base:
        return None
    token = create_action_token(username=username, action=action, target_id=target_id)
    return f"{base}/api/notifications/action?token={quote(token, safe='')}"


def execute_signed_action(token: str) -> dict[str, Any]:
    """Verify and execute a one-tap notification action (pantry or task update)."""
    payload = verify_action_token(token)
    if not payload:
        raise ValueError("This action link is invalid or has expired.")

    username = str(payload["u"])
    action = str(payload["a"])
    target_id = str(payload["id"])
    user_circles, _ = resolve_user_circles(username)

    if action in ("pantry_finished", "pantry_low"):
        from app.services.kitchen_pantry import update_pantry_item

        new_status = "out" if action == "pantry_finished" else "low"
        updated = update_pantry_item(
            target_id,
            {"status": new_status},
            current_user=username,
            user_circles=user_circles,
        )
        if not updated:
            raise LookupError("Pantry item not found or no longer accessible.")
        verb = "marked as finished (out of stock)" if new_status == "out" else "marked as running low"
        return {
            "ok": True,
            "action": action,
            "title": updated.get("name") or "Pantry item",
            "message": f"{updated.get('name') or 'Item'} {verb}.",
        }

    if action == "task_complete":
        from app.schemas import TaskUpdate
        from app.services.tasks import update_task

        updated = update_task(
            target_id,
            TaskUpdate(status="done"),
            current_user=username,
            user_circles=user_circles,
        )
        if not updated:
            raise LookupError("Task not found or no longer accessible.")
        return {
            "ok": True,
            "action": action,
            "title": updated.get("title") or "Task",
            "message": f"Completed task: {updated.get('title') or 'Task'}.",
        }

    if action == "task_snooze_1d":
        from app.schemas import TaskUpdate
        from app.services.tasks import update_task

        snooze_until = datetime.now(timezone.utc) + timedelta(days=1)
        updated = update_task(
            target_id,
            TaskUpdate(status="snoozed", snoozed_until=snooze_until),
            current_user=username,
            user_circles=user_circles,
        )
        if not updated:
            raise LookupError("Task not found or no longer accessible.")
        return {
            "ok": True,
            "action": action,
            "title": updated.get("title") or "Task",
            "message": f"Snoozed '{updated.get('title') or 'Task'}' for 1 day.",
        }

    raise ValueError(f"Unsupported notification action: {action}")


# ---------------------------------------------------------------------------
# Preferences & Subscriptions Persistence
# ---------------------------------------------------------------------------


def _default_preferences(username: str) -> dict[str, Any]:
    slug = "".join(ch for ch in username.strip().lower() if ch.isalnum() or ch in ("-", "_")) or "user"
    return {
        "username": username,
        "digest_enabled": False,
        "digest_time": "07:30",
        "timezone": "America/New_York",
        "digest_days": list(VALID_DAYS),
        "reminders_enabled": True,
        "email_enabled": False,
        "email_address": None,
        "ntfy_enabled": False,
        "ntfy_topic": f"family-{slug}",
        "webpush_enabled": False,
        "include_calendar": True,
        "include_tasks": True,
        "include_pantry": True,
        "include_upcoming": True,
        "last_digest_sent_on": None,
    }


def get_channel_capabilities() -> dict[str, Any]:
    """Report which server-level notification channels are configured."""
    settings = get_settings()
    vapid_pub, vapid_priv = get_or_create_vapid_keys()
    return {
        "ntfy_configured": bool((settings.ntfy_base_url or "").strip()),
        "ntfy_public_url": (settings.ntfy_base_url or "").strip(),
        "email_configured": bool((settings.smtp_host or "").strip()),
        "webpush_configured": bool(vapid_pub and vapid_priv),
        "vapid_public_key": vapid_pub or None,
        "public_base_url": (settings.public_base_url or "").strip() or None,
    }


def get_user_preferences(username: str) -> dict[str, Any]:
    with get_conn() as conn:
        row = conn.execute(
            """
            SELECT username, digest_enabled, digest_time, timezone, digest_days,
                   reminders_enabled, email_enabled, email_address,
                   ntfy_enabled, ntfy_topic, webpush_enabled,
                   include_calendar, include_tasks, include_pantry, include_upcoming,
                   last_digest_sent_on, updated_at
            FROM user_notification_preferences
            WHERE lower(username) = lower(%s)
            """,
            (username,),
        ).fetchone()
        sub_count = conn.execute(
            "SELECT count(*) AS cnt FROM push_subscriptions WHERE lower(username) = lower(%s)",
            (username,),
        ).fetchone()
    prefs = dict(row) if row else _default_preferences(username)
    if not prefs.get("ntfy_topic"):
        prefs["ntfy_topic"] = _default_preferences(username)["ntfy_topic"]
    prefs["push_subscription_count"] = int((sub_count or {}).get("cnt") or 0)
    prefs["channels"] = get_channel_capabilities()
    return prefs


def update_user_preferences(username: str, patch: dict[str, Any]) -> dict[str, Any]:
    current = get_user_preferences(username)
    merged = dict(current)

    if "digest_time" in patch and patch["digest_time"] is not None:
        raw_time = str(patch["digest_time"]).strip()
        parts = raw_time.split(":")
        if len(parts) != 2 or not (parts[0].isdigit() and parts[1].isdigit()):
            raise ValueError("digest_time must be formatted as HH:MM (24-hour).")
        hh, mm = int(parts[0]), int(parts[1])
        if not (0 <= hh <= 23 and 0 <= mm <= 59):
            raise ValueError("digest_time must be a valid 24-hour time between 00:00 and 23:59.")
        merged["digest_time"] = f"{hh:02d}:{mm:02d}"

    if "timezone" in patch and patch["timezone"] is not None:
        tz_name = str(patch["timezone"]).strip()
        try:
            ZoneInfo(tz_name)
        except Exception as exc:
            raise ValueError(f"Unknown IANA timezone: {tz_name}") from exc
        merged["timezone"] = tz_name

    if "digest_days" in patch and patch["digest_days"] is not None:
        cleaned_days = [str(d).strip().lower()[:3] for d in patch["digest_days"] if str(d).strip().lower()[:3] in VALID_DAYS]
        if not cleaned_days:
            raise ValueError("Select at least one day for the daily digest.")
        merged["digest_days"] = list(dict.fromkeys(cleaned_days))

    for bool_field in (
        "digest_enabled",
        "reminders_enabled",
        "email_enabled",
        "ntfy_enabled",
        "webpush_enabled",
        "include_calendar",
        "include_tasks",
        "include_pantry",
        "include_upcoming",
    ):
        if bool_field in patch and patch[bool_field] is not None:
            merged[bool_field] = bool(patch[bool_field])

    if "email_address" in patch:
        val = (patch["email_address"] or "").strip() if patch["email_address"] is not None else ""
        merged["email_address"] = val or None

    if "ntfy_topic" in patch:
        val = (patch["ntfy_topic"] or "").strip() if patch["ntfy_topic"] is not None else ""
        sanitized = "".join(ch for ch in val if ch.isalnum() or ch in ("-", "_"))[:64]
        merged["ntfy_topic"] = sanitized or _default_preferences(username)["ntfy_topic"]

    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO user_notification_preferences (
                username, digest_enabled, digest_time, timezone, digest_days,
                reminders_enabled, email_enabled, email_address,
                ntfy_enabled, ntfy_topic, webpush_enabled,
                include_calendar, include_tasks, include_pantry, include_upcoming,
                updated_at
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now())
            ON CONFLICT (username) DO UPDATE SET
                digest_enabled = EXCLUDED.digest_enabled,
                digest_time = EXCLUDED.digest_time,
                timezone = EXCLUDED.timezone,
                digest_days = EXCLUDED.digest_days,
                reminders_enabled = EXCLUDED.reminders_enabled,
                email_enabled = EXCLUDED.email_enabled,
                email_address = EXCLUDED.email_address,
                ntfy_enabled = EXCLUDED.ntfy_enabled,
                ntfy_topic = EXCLUDED.ntfy_topic,
                webpush_enabled = EXCLUDED.webpush_enabled,
                include_calendar = EXCLUDED.include_calendar,
                include_tasks = EXCLUDED.include_tasks,
                include_pantry = EXCLUDED.include_pantry,
                include_upcoming = EXCLUDED.include_upcoming,
                updated_at = now()
            """,
            (
                username,
                merged["digest_enabled"],
                merged["digest_time"],
                merged["timezone"],
                merged["digest_days"],
                merged["reminders_enabled"],
                merged["email_enabled"],
                merged["email_address"],
                merged["ntfy_enabled"],
                merged["ntfy_topic"],
                merged["webpush_enabled"],
                merged["include_calendar"],
                merged["include_tasks"],
                merged["include_pantry"],
                merged["include_upcoming"],
            ),
        )
        conn.commit()
    return get_user_preferences(username)


def save_push_subscription(
    username: str,
    *,
    endpoint: str,
    p256dh: str,
    auth: str,
    user_agent: str | None = None,
) -> dict[str, Any]:
    if not endpoint.startswith("https://"):
        raise ValueError("Push subscription endpoint must use HTTPS.")
    with get_conn() as conn:
        row = conn.execute(
            """
            INSERT INTO push_subscriptions (username, endpoint, p256dh, auth, user_agent)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (endpoint) DO UPDATE SET
                username = EXCLUDED.username,
                p256dh = EXCLUDED.p256dh,
                auth = EXCLUDED.auth,
                user_agent = EXCLUDED.user_agent
            RETURNING id, username, endpoint, created_at
            """,
            (username, endpoint.strip(), p256dh.strip(), auth.strip(), (user_agent or "")[:240] or None),
        ).fetchone()
        conn.commit()
    return dict(row)


def delete_push_subscription(username: str, endpoint: str) -> bool:
    with get_conn() as conn:
        cur = conn.execute(
            "DELETE FROM push_subscriptions WHERE lower(username) = lower(%s) AND endpoint = %s",
            (username, endpoint.strip()),
        )
        conn.commit()
    return cur.rowcount > 0


def list_recent_deliveries(username: str, limit: int = 15) -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT id, username, kind, channel, status, subject, error_message, created_at
            FROM notification_deliveries
            WHERE lower(username) = lower(%s)
            ORDER BY created_at DESC
            LIMIT %s
            """,
            (username, max(1, min(50, limit))),
        ).fetchall()
    return [dict(r) for r in rows]


def _log_delivery(
    username: str,
    kind: str,
    channel: str,
    status: str,
    subject: str | None = None,
    error_message: str | None = None,
) -> None:
    try:
        with get_conn() as conn:
            conn.execute(
                """
                INSERT INTO notification_deliveries (username, kind, channel, status, subject, error_message)
                VALUES (%s, %s, %s, %s, %s, %s)
                """,
                (username, kind, channel, status, (subject or "")[:200] or None, (error_message or "")[:400] or None),
            )
            conn.commit()
    except Exception:
        logger.debug("Could not persist notification delivery audit row", exc_info=True)


# ---------------------------------------------------------------------------
# Pluggable Channel Senders
# ---------------------------------------------------------------------------


def _ascii_header(value: str, max_len: int = 240) -> str:
    """Sanitize a string for HTTP/1.1 ASCII headers (replaces common typography, strips non-ASCII)."""
    cleaned = (
        str(value)
        .replace("\u2014", "-")
        .replace("\u2013", "-")
        .replace("\u2026", "...")
        .replace("\u2018", "'")
        .replace("\u2019", "'")
        .replace("\u201c", '"')
        .replace("\u201d", '"')
        .replace("\r", " ")
        .replace("\n", " ")
    )
    return cleaned.encode("ascii", "ignore").decode("ascii").strip()[:max_len]


def send_ntfy(
    *,
    topic: str,
    title: str,
    message: str,
    priority: int = 3,
    tags: list[str] | None = None,
    click_url: str | None = None,
    actions: list[str] | None = None,
) -> None:
    settings = get_settings()
    base = (settings.ntfy_base_url or "").strip().rstrip("/")
    if not base:
        raise RuntimeError("NTFY_BASE_URL is not configured.")
    safe_topic = "".join(ch for ch in topic.strip() if ch.isalnum() or ch in ("-", "_"))
    if not safe_topic:
        raise ValueError("Invalid ntfy topic.")

    headers: dict[str, str] = {
        "Title": _ascii_header(title, max_len=160) or "Krakari",
        "Priority": str(max(1, min(5, int(priority)))),
    }
    if tags:
        headers["Tags"] = _ascii_header(",".join(tags[:6]), max_len=120)
    if click_url:
        headers["Click"] = _ascii_header(click_url, max_len=512)
    if actions:
        headers["Actions"] = "; ".join(_ascii_header(a, max_len=512) for a in actions[:3])
    if (settings.ntfy_token or "").strip():
        headers["Authorization"] = f"Bearer {settings.ntfy_token.strip()}"

    resp = httpx.post(
        f"{base}/{safe_topic}",
        content=message.encode("utf-8"),
        headers=headers,
        timeout=10.0,
        follow_redirects=False,
    )
    resp.raise_for_status()


def send_email(
    *,
    to_address: str,
    subject: str,
    text_body: str,
    html_body: str | None = None,
) -> None:
    settings = get_settings()
    host = (settings.smtp_host or "").strip()
    if not host:
        raise RuntimeError("SMTP_HOST is not configured.")
    from_addr = (settings.smtp_from or settings.smtp_username or "").strip()
    if not from_addr:
        raise RuntimeError("SMTP_FROM or SMTP_USERNAME must be configured to send email notifications.")

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = from_addr
    msg["To"] = to_address.strip()
    msg.set_content(text_body)
    if html_body:
        msg.add_alternative(html_body, subtype="html")

    port = int(settings.smtp_port or 587)
    if port == 465:
        with smtplib.SMTP_SSL(host, port, timeout=15) as server:
            if settings.smtp_username:
                server.login(settings.smtp_username, settings.smtp_password)
            server.send_message(msg)
    else:
        with smtplib.SMTP(host, port, timeout=15) as server:
            if settings.smtp_use_tls:
                server.starttls()
            if settings.smtp_username:
                server.login(settings.smtp_username, settings.smtp_password)
            server.send_message(msg)


def send_webpush(
    *,
    username: str,
    title: str,
    body: str,
    url: str | None = None,
    tag: str | None = None,
) -> int:
    settings = get_settings()
    pub, priv = get_or_create_vapid_keys()
    if not pub or not priv:
        raise RuntimeError("VAPID_PUBLIC_KEY and VAPID_PRIVATE_KEY are not configured.")
    try:
        from pywebpush import WebPushException, webpush
    except ImportError as exc:
        raise RuntimeError("pywebpush is not installed in this environment.") from exc

    with get_conn() as conn:
        subs = conn.execute(
            "SELECT id, endpoint, p256dh, auth FROM push_subscriptions WHERE lower(username) = lower(%s)",
            (username,),
        ).fetchall()
    if not subs:
        return 0

    payload = json.dumps(
        {
            "title": title,
            "body": body,
            "url": url or (settings.public_base_url or "/"),
            "tag": tag or "krakari",
        }
    )
    vapid_sub = (settings.vapid_subject or "").strip()
    if not vapid_sub:
        pub_host = urlparse((settings.public_base_url or "").strip()).hostname or "localhost"
        vapid_sub = f"mailto:noreply@{pub_host}"
    sent = 0
    stale_ids: list[str] = []
    for sub in subs:
        try:
            webpush(
                subscription_info={
                    "endpoint": sub["endpoint"],
                    "keys": {"p256dh": sub["p256dh"], "auth": sub["auth"]},
                },
                data=payload,
                vapid_private_key=priv,
                vapid_claims={"sub": vapid_sub},
                ttl=3600,
            )
            sent += 1
        except WebPushException as exc:
            status = getattr(getattr(exc, "response", None), "status_code", None)
            if status in (404, 410):
                stale_ids.append(str(sub["id"]))
            else:
                logger.warning("WebPush delivery failed for %s: %s", username, exc)
        except Exception as exc:
            logger.warning("WebPush error for %s: %s", username, exc)

    if stale_ids:
        with get_conn() as conn:
            conn.execute("DELETE FROM push_subscriptions WHERE id = ANY(%s::uuid[])", (stale_ids,))
            conn.commit()
    return sent


# ---------------------------------------------------------------------------
# Digest Renderer (Plain Text + Mobile-Friendly HTML + ntfy Actions)
# ---------------------------------------------------------------------------


def render_daily_digest(
    username: str,
    prefs: dict[str, Any],
    insights: dict[str, Any],
) -> dict[str, Any]:
    """Build subject, plain-text, HTML, and ntfy action buttons for a user's daily briefing."""
    today_label = date.today().strftime("%A, %b %d")
    household_name = get_settings().household_name or "Krakari"
    subject = f"{household_name} Daily Briefing — {today_label}"

    cal = (insights.get("calendar_today") or []) if prefs.get("include_calendar", True) else []
    tasks = (insights.get("open_tasks") or []) if prefs.get("include_tasks", True) else []
    pantry = (insights.get("expiring_pantry") or []) if prefs.get("include_pantry", True) else []
    upcoming = (insights.get("upcoming") or []) if prefs.get("include_upcoming", True) else []

    text_lines: list[str] = [f"Good morning, {username}! Here is your briefing for {today_label}:", ""]
    html_sections: list[str] = []
    ntfy_actions: list[str] = []

    if cal:
        text_lines.append(f"TODAY'S CALENDAR ({len(cal)}):")
        items_html = []
        for ev in cal[:6]:
            t = ev.get("summary") or ev.get("title") or "Event"
            when = ev.get("start") or ev.get("time") or ""
            text_lines.append(f"  - {t}" + (f" ({when})" if when else ""))
            items_html.append(f"<li><strong>{html.escape(str(t))}</strong>" + (f" <span style='color:#6b7280'>({html.escape(str(when))})</span>" if when else "") + "</li>")
        text_lines.append("")
        html_sections.append(f"<h3 style='margin:16px 0 6px;color:#1c1917'>Today's Calendar</h3><ul style='margin:0;padding-left:18px'>{''.join(items_html)}</ul>")

    if tasks:
        text_lines.append(f"OPEN TASKS ({len(tasks)}):")
        items_html = []
        for t in tasks[:8]:
            title = str(t.get("title") or "Task")
            tid = str(t.get("id") or "")
            due = t.get("due_at") or ""
            text_lines.append(f"  - {title}" + (f" (due {str(due)[:10]})" if due else ""))
            done_url = build_action_url(username, "task_complete", tid) if tid else None
            snooze_url = build_action_url(username, "task_snooze_1d", tid) if tid else None
            if done_url and len(ntfy_actions) < 2:
                ntfy_actions.append(f"http, Done: {title[:22]}, {done_url}, method=POST")
            pills = ""
            if done_url:
                pills += f" <a href='{done_url}' style='display:inline-block;padding:2px 8px;border-radius:999px;background:#047857;color:#fff;text-decoration:none;font-size:12px;margin-left:6px'>Mark done</a>"
            if snooze_url:
                pills += f" <a href='{snooze_url}' style='display:inline-block;padding:2px 8px;border-radius:999px;background:#e7e5e4;color:#292524;text-decoration:none;font-size:12px;margin-left:4px'>Snooze 1d</a>"
            items_html.append(f"<li style='margin:6px 0'><strong>{html.escape(title)}</strong>{pills}</li>")
        text_lines.append("")
        html_sections.append(f"<h3 style='margin:16px 0 6px;color:#1c1917'>Tasks &amp; Open Loops</h3><ul style='margin:0;padding-left:18px'>{''.join(items_html)}</ul>")

    if pantry:
        text_lines.append(f"EXPIRING SOON IN KITCHEN ({len(pantry)}):")
        items_html = []
        for item in pantry[:6]:
            name = str(item.get("name") or "Item")
            pid = str(item.get("id") or "")
            days = item.get("days_until_expiry")
            when = "expired" if (days is not None and days < 0) else ("today" if days == 0 else (f"in {days}d" if days is not None else "soon"))
            text_lines.append(f"  - Eat {name} ({when})")
            fin_url = build_action_url(username, "pantry_finished", pid) if pid else None
            if fin_url and len(ntfy_actions) < 3:
                ntfy_actions.append(f"http, Finished {name[:18]}, {fin_url}, method=POST")
            pill = (
                f" <a href='{fin_url}' style='display:inline-block;padding:2px 8px;border-radius:999px;background:#d97706;color:#fff;text-decoration:none;font-size:12px;margin-left:6px'>I finished this</a>"
                if fin_url
                else ""
            )
            items_html.append(f"<li style='margin:6px 0'><strong>{html.escape(name)}</strong> <span style='color:#b45309'>({html.escape(when)})</span>{pill}</li>")
        text_lines.append("")
        html_sections.append(f"<h3 style='margin:16px 0 6px;color:#b45309'>Use Soon (Fridge / Pantry)</h3><ul style='margin:0;padding-left:18px'>{''.join(items_html)}</ul>")

    if upcoming:
        text_lines.append(f"UPCOMING & EXPIRING RECORDS ({len(upcoming)}):")
        items_html = []
        for ev in upcoming[:5]:
            title = str(ev.get("title") or "Event")
            label = str(ev.get("date_label") or ev.get("event_date") or "")
            text_lines.append(f"  - {title}" + (f" ({label})" if label else ""))
            items_html.append(f"<li><strong>{html.escape(title)}</strong>" + (f" <span style='color:#6b7280'>({html.escape(label)})</span>" if label else "") + "</li>")
        text_lines.append("")
        html_sections.append(f"<h3 style='margin:16px 0 6px;color:#1c1917'>Upcoming &amp; Expiring</h3><ul style='margin:0;padding-left:18px'>{''.join(items_html)}</ul>")

    has_items = bool(cal or tasks or pantry or upcoming)
    if not has_items:
        text_lines.append("All clear today — no overdue tasks, expiring pantry items, or urgent reminders.")
        html_sections.append("<p style='color:#57534e'>All clear today — no overdue tasks, expiring pantry items, or urgent reminders.</p>")

    app_url = (get_settings().public_base_url or "").strip().rstrip("/")
    briefing_url = f"{app_url}/?briefing=today" if app_url else ""
    footer_html = (
        f"<p style='margin-top:20px;font-size:12px;color:#78716c'><a href='{briefing_url}' style='color:#047857'>Open Today's Briefing in {html.escape(household_name)}</a> · Manage notification preferences in Settings.</p>"
        if briefing_url
        else ""
    )
    html_body = (
        "<div style='font-family:-apple-system,BlinkMacSystemFont,Segoe UI,sans-serif;max-width:560px;margin:0 auto;padding:20px;color:#1c1917;line-height:1.5'>"
        f"<h2 style='margin:0 0 4px'>Good morning, {html.escape(username)}</h2>"
        f"<p style='margin:0 0 14px;color:#78716c;font-size:14px'>{html.escape(today_label)}</p>"
        f"{''.join(html_sections)}"
        f"{footer_html}"
        "</div>"
    )
    return {
        "subject": subject,
        "text": "\n".join(text_lines).strip(),
        "html": html_body,
        "ntfy_actions": ntfy_actions,
        "has_items": has_items,
        "click_url": briefing_url or "/?briefing=today",
    }


@dataclass(frozen=True)
class NotificationMessage:
    """Normalized notification payload dispatched to registered NotificationChannel plugins."""

    kind: str
    title: str
    text_body: str
    html_body: str | None = None
    priority: int = 3
    tags: list[str] | None = None
    click_url: str | None = None
    ntfy_actions: list[str] | None = None


class NotificationChannel(Protocol):
    """Pluggable delivery channel protocol (ntfy, SMTP email, Web Push, Resend/SES, webhooks)."""

    name: str

    def is_enabled(self, prefs: dict[str, Any]) -> bool: ...

    def deliver(self, username: str, msg: NotificationMessage, prefs: dict[str, Any]) -> tuple[str, str]:
        """Deliver notification and return `(delivery_status, human_result)`."""
        ...


class NtfyNotificationChannel:
    name = "ntfy"

    def is_enabled(self, prefs: dict[str, Any]) -> bool:
        return bool(prefs.get("ntfy_enabled") and prefs.get("ntfy_topic"))

    def deliver(self, username: str, msg: NotificationMessage, prefs: dict[str, Any]) -> tuple[str, str]:
        ntfy_click = (
            msg.click_url
            if (msg.click_url and msg.click_url.startswith(("http://", "https://")))
            else (get_settings().public_base_url or None)
        )
        send_ntfy(
            topic=str(prefs["ntfy_topic"]),
            title=msg.title,
            message=msg.text_body,
            priority=msg.priority,
            tags=msg.tags,
            click_url=ntfy_click,
            actions=msg.ntfy_actions,
        )
        return "sent", "sent"


class EmailSmtpNotificationChannel:
    name = "email"

    def is_enabled(self, prefs: dict[str, Any]) -> bool:
        return bool(prefs.get("email_enabled") and prefs.get("email_address"))

    def deliver(self, username: str, msg: NotificationMessage, prefs: dict[str, Any]) -> tuple[str, str]:
        send_email(
            to_address=str(prefs["email_address"]),
            subject=msg.title,
            text_body=msg.text_body,
            html_body=msg.html_body,
        )
        return "sent", "sent"


class WebPushNotificationChannel:
    name = "webpush"

    def is_enabled(self, prefs: dict[str, Any]) -> bool:
        return bool(prefs.get("webpush_enabled"))

    def deliver(self, username: str, msg: NotificationMessage, prefs: dict[str, Any]) -> tuple[str, str]:
        count = send_webpush(
            username=username,
            title=msg.title,
            body=msg.text_body[:240],
            url=msg.click_url or (get_settings().public_base_url or "/"),
            tag=f"fb-{msg.kind}",
        )
        status = "sent" if count > 0 else "skipped"
        return status, f"{status} ({count} devices)"


_NOTIFICATION_CHANNELS: dict[str, NotificationChannel] = {
    "ntfy": NtfyNotificationChannel(),
    "email": EmailSmtpNotificationChannel(),
    "webpush": WebPushNotificationChannel(),
}


def register_notification_channel(channel: NotificationChannel) -> None:
    """Register a custom NotificationChannel plugin (e.g., Resend, SES, Slack, Discord, Pushover)."""
    _NOTIFICATION_CHANNELS[channel.name.strip().lower()] = channel


def unregister_notification_channel(name: str) -> None:
    _NOTIFICATION_CHANNELS.pop(name.strip().lower(), None)


def available_notification_channels() -> list[str]:
    return sorted(_NOTIFICATION_CHANNELS.keys())


def get_notification_channel(name: str) -> NotificationChannel | None:
    return _NOTIFICATION_CHANNELS.get(name.strip().lower())


def dispatch_to_user(
    *,
    username: str,
    kind: str,
    title: str,
    text_body: str,
    html_body: str | None = None,
    priority: int = 3,
    tags: list[str] | None = None,
    click_url: str | None = None,
    ntfy_actions: list[str] | None = None,
    prefs: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Send a notification across all registered channels enabled for `username`."""
    user_prefs = prefs or get_user_preferences(username)
    msg = NotificationMessage(
        kind=kind,
        title=title,
        text_body=text_body,
        html_body=html_body,
        priority=priority,
        tags=tags,
        click_url=click_url,
        ntfy_actions=ntfy_actions,
    )
    results: dict[str, str] = {}

    for channel_name, channel in list(_NOTIFICATION_CHANNELS.items()):
        if not channel.is_enabled(user_prefs):
            continue
        try:
            status, detail = channel.deliver(username, msg, user_prefs)
            results[channel_name] = detail
            _log_delivery(username, kind, channel_name, status, title)
        except Exception as exc:
            results[channel_name] = f"failed: {exc}"
            _log_delivery(username, kind, channel_name, "failed", title, str(exc))

    return results


def send_user_digest_now(username: str, user_circles: list[str] | None = None) -> dict[str, Any]:
    """Build and immediately deliver a user's personalized Daily Digest."""
    prefs = get_user_preferences(username)
    circles = user_circles if user_circles is not None else resolve_user_circles(username)[0]
    insights = get_insights(current_user=username, user_circles=circles)
    rendered = render_daily_digest(username, prefs, insights)
    results = dispatch_to_user(
        username=username,
        kind="daily_digest",
        title=rendered["subject"],
        text_body=rendered["text"],
        html_body=rendered["html"],
        priority=3,
        tags=["sunrise", "house"],
        click_url=rendered["click_url"],
        ntfy_actions=rendered["ntfy_actions"],
        prefs=prefs,
    )
    return {"subject": rendered["subject"], "has_items": rendered["has_items"], "results": results}


# ---------------------------------------------------------------------------
# Background Scheduler (Called Every ~60s from app/worker.py)
# ---------------------------------------------------------------------------


def process_due_notifications(now_utc: datetime | None = None) -> dict[str, int]:
    """Dispatch due task reminders and per-user scheduled daily digests."""
    now = now_utc or datetime.now(timezone.utc)
    reminders_sent = 0
    digests_sent = 0

    # 1. Real-time due task reminders
    with get_conn() as conn:
        due_tasks = conn.execute(
            """
            SELECT id, title, notes, due_at, priority, assignee, owner_user, visibility
            FROM tasks
            WHERE status = 'open'
              AND remind_at IS NOT NULL
              AND remind_at <= %s
              AND notified_at IS NULL
            ORDER BY remind_at ASC
            LIMIT 25
            """,
            (now,),
        ).fetchall()

    for task in due_tasks:
        tid = str(task["id"])
        target_user = (task.get("assignee") or task.get("owner_user") or "").strip()
        if not target_user:
            continue
        prefs = get_user_preferences(target_user)
        if prefs.get("reminders_enabled", True):
            done_url = build_action_url(target_user, "task_complete", tid)
            snooze_url = build_action_url(target_user, "task_snooze_1d", tid)
            actions: list[str] = []
            if done_url:
                actions.append(f"http, Mark Done, {done_url}, method=POST")
            if snooze_url:
                actions.append(f"http, Snooze 1d, {snooze_url}, method=POST")
            body = f"Reminder: {task['title']}" + (f"\n{task['notes']}" if task.get("notes") else "")
            app_url = (get_settings().public_base_url or "").strip().rstrip("/")
            tasks_url = f"{app_url}/tasks" if app_url else "/tasks"
            dispatch_to_user(
                username=target_user,
                kind="task_reminder",
                title=f"Reminder: {task['title']}",
                text_body=body,
                priority=4 if task.get("priority") == "high" else 3,
                tags=["bell", "memo"],
                click_url=tasks_url,
                ntfy_actions=actions,
                prefs=prefs,
            )
            reminders_sent += 1

        with get_conn() as conn:
            conn.execute("UPDATE tasks SET notified_at = now() WHERE id = %s::uuid", (tid,))
            conn.commit()

    # 2. Scheduled per-user daily digests
    with get_conn() as conn:
        pref_rows = conn.execute(
            """
            SELECT username, digest_enabled, digest_time, timezone, digest_days,
                   last_digest_sent_on
            FROM user_notification_preferences
            WHERE digest_enabled = true
            """
        ).fetchall()

    active_members = {m["username"].lower(): m["username"] for m in list_household_members() if m.get("active", True)}

    for row in pref_rows:
        uname = str(row["username"])
        if active_members and uname.lower() not in active_members:
            continue
        try:
            tz = ZoneInfo(row.get("timezone") or "America/New_York")
        except Exception:
            tz = timezone.utc
        local_now = now.astimezone(tz)
        local_today = local_now.date()
        if row.get("last_digest_sent_on") == local_today:
            continue

        day_key = _WEEKDAY_KEYS[local_now.weekday()]
        allowed_days = [str(d).lower()[:3] for d in (row.get("digest_days") or VALID_DAYS)]
        if day_key not in allowed_days:
            continue

        target_hhmm = str(row.get("digest_time") or "07:30")
        current_hhmm = local_now.strftime("%H:%M")
        if current_hhmm < target_hhmm:
            continue

        try:
            send_user_digest_now(uname)
            with get_conn() as conn:
                conn.execute(
                    "UPDATE user_notification_preferences SET last_digest_sent_on = %s, updated_at = now() WHERE lower(username) = lower(%s)",
                    (local_today, uname),
                )
                conn.commit()
            digests_sent += 1
        except Exception:
            logger.exception("Failed to send scheduled daily digest for %s", uname)

    return {"reminders_sent": reminders_sent, "digests_sent": digests_sent}
