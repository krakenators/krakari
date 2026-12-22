"""Native Google Connector tools (Calendar v3 + Gmail v1) powered by `user_connectors` (Phase 2E/2D).

Exposes live per-user tools using `DiscoveredMCPTool` so they plug seamlessly into:
- Chat tool-calling (`app/services/chat.py`)
- Persistent approval cards (`app/services/mcp_actions.py` / `ActionConfirmCard.svelte`)
- Today's Briefing & Daily Digest (`app/services/insights.py`)
"""

from __future__ import annotations

import base64
import logging
from datetime import date, datetime, timedelta, timezone
from email.message import EmailMessage
from typing import Any

import httpx

from app.mcp_client import DiscoveredMCPTool
from app.services.connectors import get_valid_access_token

logger = logging.getLogger(__name__)

GOOGLE_CALENDAR_API = "https://www.googleapis.com/calendar/v3"
GOOGLE_GMAIL_API = "https://gmail.googleapis.com/gmail/v1"
CONNECTOR_SERVER_NAME = "connector_google"
CONNECTOR_SERVER_LABEL = "Google (Calendar & Gmail)"


def _google_tool_specs() -> list[DiscoveredMCPTool]:
    return [
        DiscoveredMCPTool(
            server_name=CONNECTOR_SERVER_NAME,
            server_label=CONNECTOR_SERVER_LABEL,
            raw_name="list_calendar_events",
            namespaced_name="connector__google__list_calendar_events",
            description="List upcoming events from the signed-in user's connected Google Calendar.",
            input_schema={
                "type": "object",
                "properties": {
                    "days_ahead": {
                        "type": "integer",
                        "description": "Number of days ahead to fetch (1 to 30, default 7).",
                    },
                    "query": {
                        "type": "string",
                        "description": "Optional free-text search filter for calendar events.",
                    },
                    "max_results": {
                        "type": "integer",
                        "description": "Maximum events to return (default 12, max 25).",
                    },
                },
            },
            requires_confirmation=False,
        ),
        DiscoveredMCPTool(
            server_name=CONNECTOR_SERVER_NAME,
            server_label=CONNECTOR_SERVER_LABEL,
            raw_name="create_calendar_event",
            namespaced_name="connector__google__create_calendar_event",
            description=(
                "Create a new event on the signed-in user's Google Calendar. "
                "Requires explicit user confirmation before executing."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "summary": {"type": "string", "description": "Title of the calendar event."},
                    "start_iso": {
                        "type": "string",
                        "description": "Start timestamp in ISO-8601 format (e.g. 2026-12-20T14:00:00-05:00) or YYYY-MM-DD for all-day.",
                    },
                    "end_iso": {
                        "type": "string",
                        "description": "End timestamp in ISO-8601 format or YYYY-MM-DD for all-day.",
                    },
                    "description": {"type": "string", "description": "Optional event notes/details."},
                    "location": {"type": "string", "description": "Optional location or address."},
                },
                "required": ["summary", "start_iso", "end_iso"],
            },
            requires_confirmation=True,
        ),
        DiscoveredMCPTool(
            server_name=CONNECTOR_SERVER_NAME,
            server_label=CONNECTOR_SERVER_LABEL,
            raw_name="search_gmail",
            namespaced_name="connector__google__search_gmail",
            description="Search the signed-in user's connected Gmail inbox using standard Gmail search syntax.",
            input_schema={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Gmail search query (e.g. 'from:vet subject:Buddy' or 'label:FamilyBrain').",
                    },
                    "max_results": {
                        "type": "integer",
                        "description": "Maximum messages to return (default 6, max 15).",
                    },
                },
                "required": ["query"],
            },
            requires_confirmation=False,
        ),
        DiscoveredMCPTool(
            server_name=CONNECTOR_SERVER_NAME,
            server_label=CONNECTOR_SERVER_LABEL,
            raw_name="read_gmail_message",
            namespaced_name="connector__google__read_gmail_message",
            description="Read the full plain-text content of a specific Gmail message by message_id.",
            input_schema={
                "type": "object",
                "properties": {
                    "message_id": {"type": "string", "description": "Gmail message ID returned by search_gmail."},
                },
                "required": ["message_id"],
            },
            requires_confirmation=False,
        ),
        DiscoveredMCPTool(
            server_name=CONNECTOR_SERVER_NAME,
            server_label=CONNECTOR_SERVER_LABEL,
            raw_name="create_gmail_draft",
            namespaced_name="connector__google__create_gmail_draft",
            description=(
                "Create a draft email in the signed-in user's Gmail (never sends automatically). "
                "Requires explicit user confirmation before executing."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "to": {"type": "string", "description": "Recipient email address."},
                    "subject": {"type": "string", "description": "Email subject line."},
                    "body": {"type": "string", "description": "Plain-text body of the draft email."},
                },
                "required": ["to", "subject", "body"],
            },
            requires_confirmation=True,
        ),
    ]


def get_connector_tools_for_user(
    username: str | None,
) -> tuple[list[dict[str, Any]], dict[str, DiscoveredMCPTool], str]:
    """Return `(openai_tools, tool_map, system_prompt_snippet)` for any connected accounts."""
    if not username:
        return [], {}, ""
    token_pair = get_valid_access_token(username, "google")
    if not token_pair:
        return [], {}, ""
    _, row = token_pair
    specs = _google_tool_specs()
    openai_tools = [
        {
            "type": "function",
            "function": {
                "name": t.namespaced_name,
                "description": t.description,
                "parameters": t.input_schema,
            },
        }
        for t in specs
    ]
    tool_map = {t.namespaced_name: t for t in specs}
    acct = row.get("account_email") or username
    prompt = (
        f"Connected Personal Account: Google Calendar & Gmail ({acct}). "
        "Use `connector__google__list_calendar_events` for live schedule questions and "
        "`connector__google__search_gmail` / `connector__google__read_gmail_message` for email lookups. "
        "Creating a calendar event or Gmail draft will automatically prompt the user for confirmation."
    )
    return openai_tools, tool_map, prompt


def _decode_gmail_body(payload: dict[str, Any]) -> str:
    """Extract readable plain-text body from a Gmail message payload."""
    mime = (payload.get("mimeType") or "").lower()
    body_data = (payload.get("body") or {}).get("data")
    if mime == "text/plain" and body_data:
        padded = body_data + "=" * (-len(body_data) % 4)
        return base64.urlsafe_b64decode(padded).decode("utf-8", errors="replace")
    for part in payload.get("parts") or []:
        text = _decode_gmail_body(part)
        if text:
            return text
    if body_data:
        padded = body_data + "=" * (-len(body_data) % 4)
        return base64.urlsafe_b64decode(padded).decode("utf-8", errors="replace")
    return ""


def get_google_calendar_today(
    username: str | None,
    reference_date: date | None = None,
    days_ahead: int = 2,
    timeout: float = 3.5,
) -> list[dict[str, Any]]:
    """Fetch upcoming Google Calendar events formatted for Today's Briefing & Daily Digest."""
    if not username:
        return []
    token_pair = get_valid_access_token(username, "google")
    if not token_pair:
        return []
    access_token, row = token_pair
    ref = reference_date or date.today()
    time_min = datetime(ref.year, ref.month, ref.day, 0, 0, 0, tzinfo=timezone.utc).isoformat()
    time_max = (datetime(ref.year, ref.month, ref.day, 23, 59, 59, tzinfo=timezone.utc) + timedelta(days=days_ahead)).isoformat()

    try:
        resp = httpx.get(
            f"{GOOGLE_CALENDAR_API}/calendars/primary/events",
            headers={"Authorization": f"Bearer {access_token}"},
            params={
                "timeMin": time_min,
                "timeMax": time_max,
                "singleEvents": "true",
                "orderBy": "startTime",
                "maxResults": 10,
            },
            timeout=timeout,
            follow_redirects=False,
        )
        if resp.status_code >= 400:
            logger.warning("Google Calendar briefing fetch returned %s for %s", resp.status_code, username)
            return []
        items = resp.json().get("items") or []
    except Exception as exc:
        logger.warning("Google Calendar briefing fetch failed for %s: %s", username, exc)
        return []

    source_label = row.get("account_email") or "Google Calendar"
    out: list[dict[str, Any]] = []
    for ev in items:
        start_obj = ev.get("start") or {}
        end_obj = ev.get("end") or {}
        start_val = start_obj.get("dateTime") or start_obj.get("date") or ""
        end_val = end_obj.get("dateTime") or end_obj.get("date") or ""
        out.append(
            {
                "id": ev.get("id") or "",
                "title": ev.get("summary") or "(No title)",
                "summary": ev.get("summary") or "(No title)",
                "start": start_val,
                "end": end_val,
                "all_day": bool(start_obj.get("date") and not start_obj.get("dateTime")),
                "location": ev.get("location") or "",
                "source": source_label,
            }
        )
    return out


def test_google_connector(username: str) -> dict[str, Any]:
    """Verify the user's Google connector token works against Calendar API."""
    token_pair = get_valid_access_token(username, "google")
    if not token_pair:
        return {"ok": False, "error": "Google account is not connected or needs reconnection."}
    access_token, row = token_pair
    resp = httpx.get(
        f"{GOOGLE_CALENDAR_API}/calendars/primary",
        headers={"Authorization": f"Bearer {access_token}"},
        timeout=10.0,
        follow_redirects=False,
    )
    if resp.status_code >= 400:
        return {"ok": False, "error": f"Google Calendar API returned HTTP {resp.status_code}."}
    cal = resp.json()
    return {
        "ok": True,
        "account_email": row.get("account_email"),
        "calendar_summary": cal.get("summary") or "Primary Calendar",
        "timezone": cal.get("timeZone"),
    }


def call_connector_tool(
    *,
    server_name: str,
    tool_name: str,
    arguments: dict[str, Any],
    current_user: str,
) -> dict[str, Any]:
    """Execute a native connector tool using the signed-in user's fresh OAuth2 access token."""
    if server_name != CONNECTOR_SERVER_NAME:
        return {"ok": False, "is_error": True, "error": f"Unknown connector server: {server_name}"}

    token_pair = get_valid_access_token(current_user, "google")
    if not token_pair:
        return {
            "ok": False,
            "is_error": True,
            "error": "Google account is not connected or needs reconnection in Settings -> Connectors.",
        }
    access_token, _ = token_pair
    headers = {"Authorization": f"Bearer {access_token}"}

    if tool_name == "list_calendar_events":
        days = max(1, min(int(arguments.get("days_ahead") or 7), 30))
        max_res = max(1, min(int(arguments.get("max_results") or 12), 25))
        now = datetime.now(timezone.utc)
        params: dict[str, Any] = {
            "timeMin": now.isoformat(),
            "timeMax": (now + timedelta(days=days)).isoformat(),
            "singleEvents": "true",
            "orderBy": "startTime",
            "maxResults": max_res,
        }
        if arguments.get("query"):
            params["q"] = str(arguments["query"]).strip()
        resp = httpx.get(
            f"{GOOGLE_CALENDAR_API}/calendars/primary/events",
            headers=headers,
            params=params,
            timeout=15.0,
            follow_redirects=False,
        )
        if resp.status_code >= 400:
            return {"ok": False, "is_error": True, "error": f"Calendar API error ({resp.status_code})"}
        events = [
            {
                "id": e.get("id"),
                "summary": e.get("summary") or "(No title)",
                "start": (e.get("start") or {}).get("dateTime") or (e.get("start") or {}).get("date"),
                "end": (e.get("end") or {}).get("dateTime") or (e.get("end") or {}).get("date"),
                "location": e.get("location"),
                "description": (e.get("description") or "")[:300],
            }
            for e in (resp.json().get("items") or [])
        ]
        return {"ok": True, "events": events, "count": len(events)}

    if tool_name == "create_calendar_event":
        summary = str(arguments.get("summary") or "").strip()
        start_iso = str(arguments.get("start_iso") or "").strip()
        end_iso = str(arguments.get("end_iso") or "").strip()
        if not summary or not start_iso or not end_iso:
            return {"ok": False, "is_error": True, "error": "summary, start_iso, and end_iso are required."}
        is_all_day = len(start_iso) == 10 and "T" not in start_iso
        body: dict[str, Any] = {
            "summary": summary,
            "start": {"date": start_iso} if is_all_day else {"dateTime": start_iso},
            "end": {"date": end_iso} if is_all_day else {"dateTime": end_iso},
        }
        if arguments.get("description"):
            body["description"] = str(arguments["description"])
        if arguments.get("location"):
            body["location"] = str(arguments["location"])
        resp = httpx.post(
            f"{GOOGLE_CALENDAR_API}/calendars/primary/events",
            headers=headers,
            json=body,
            timeout=15.0,
            follow_redirects=False,
        )
        if resp.status_code >= 400:
            return {"ok": False, "is_error": True, "error": f"Failed to create event ({resp.status_code})"}
        created = resp.json()
        return {
            "ok": True,
            "id": created.get("id"),
            "summary": created.get("summary"),
            "htmlLink": created.get("htmlLink"),
        }

    if tool_name == "search_gmail":
        query = str(arguments.get("query") or "").strip()
        max_res = max(1, min(int(arguments.get("max_results") or 6), 15))
        resp = httpx.get(
            f"{GOOGLE_GMAIL_API}/users/me/messages",
            headers=headers,
            params={"q": query, "maxResults": max_res},
            timeout=15.0,
            follow_redirects=False,
        )
        if resp.status_code >= 400:
            return {"ok": False, "is_error": True, "error": f"Gmail search error ({resp.status_code})"}
        msg_refs = resp.json().get("messages") or []
        summaries: list[dict[str, Any]] = []
        for ref in msg_refs[:max_res]:
            mid = ref.get("id")
            if not mid:
                continue
            m_resp = httpx.get(
                f"{GOOGLE_GMAIL_API}/users/me/messages/{mid}",
                headers=headers,
                params={"format": "metadata", "metadataHeaders": ["From", "Subject", "Date"]},
                timeout=10.0,
                follow_redirects=False,
            )
            if m_resp.status_code != 200:
                continue
            m = m_resp.json()
            hdrs = {h["name"].lower(): h["value"] for h in (m.get("payload", {}).get("headers") or [])}
            summaries.append(
                {
                    "message_id": mid,
                    "subject": hdrs.get("subject", "(No subject)"),
                    "from": hdrs.get("from", ""),
                    "date": hdrs.get("date", ""),
                    "snippet": m.get("snippet", ""),
                }
            )
        return {"ok": True, "messages": summaries, "count": len(summaries)}

    if tool_name == "read_gmail_message":
        mid = str(arguments.get("message_id") or "").strip()
        if not mid or "/" in mid or ".." in mid:
            return {"ok": False, "is_error": True, "error": "Valid message_id is required."}
        resp = httpx.get(
            f"{GOOGLE_GMAIL_API}/users/me/messages/{mid}",
            headers=headers,
            params={"format": "full"},
            timeout=15.0,
            follow_redirects=False,
        )
        if resp.status_code >= 400:
            return {"ok": False, "is_error": True, "error": f"Gmail read error ({resp.status_code})"}
        m = resp.json()
        hdrs = {h["name"].lower(): h["value"] for h in (m.get("payload", {}).get("headers") or [])}
        text = _decode_gmail_body(m.get("payload") or {})
        return {
            "ok": True,
            "message_id": mid,
            "subject": hdrs.get("subject", ""),
            "from": hdrs.get("from", ""),
            "date": hdrs.get("date", ""),
            "body": text[:6000],
        }

    if tool_name == "create_gmail_draft":
        to_addr = str(arguments.get("to") or "").strip()
        subject = str(arguments.get("subject") or "").strip()
        body_text = str(arguments.get("body") or "")
        if not to_addr or not subject:
            return {"ok": False, "is_error": True, "error": "to and subject are required."}
        msg = EmailMessage()
        msg["To"] = to_addr
        msg["Subject"] = subject
        msg.set_content(body_text)
        raw_b64 = base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii")
        resp = httpx.post(
            f"{GOOGLE_GMAIL_API}/users/me/drafts",
            headers=headers,
            json={"message": {"raw": raw_b64}},
            timeout=15.0,
            follow_redirects=False,
        )
        if resp.status_code >= 400:
            return {"ok": False, "is_error": True, "error": f"Failed to create Gmail draft ({resp.status_code})"}
        draft = resp.json()
        return {"ok": True, "draft_id": draft.get("id"), "to": to_addr, "subject": subject}

    return {"ok": False, "is_error": True, "error": f"Unknown Google connector tool: {tool_name}"}
