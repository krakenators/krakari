"""Native Google Connector tools (Calendar v3 + Gmail v1) powered by `user_connectors` (Phase 2E/2D).

Exposes live per-user tools using `DiscoveredMCPTool` so they plug seamlessly into:
- Chat tool-calling (`app/services/chat.py`)
- Persistent approval cards (`app/services/mcp_actions.py` / `ActionConfirmCard.svelte`)
- Today's Briefing & Daily Digest (`app/services/insights.py`)
"""

from __future__ import annotations

import base64
import html as _html
import logging
import re
from datetime import date, datetime, timedelta, timezone
from email.message import EmailMessage
from typing import Any
from urllib.parse import quote

import httpx

from app.mcp_client import DiscoveredMCPTool
from app.services.connectors import (
    get_shared_connector_tokens,
    get_valid_access_token,
    get_valid_access_token_by_id,
)

logger = logging.getLogger(__name__)

GOOGLE_CALENDAR_API = "https://www.googleapis.com/calendar/v3"
GOOGLE_GMAIL_API = "https://gmail.googleapis.com/gmail/v1"
CONNECTOR_SERVER_NAME = "connector_google"
CONNECTOR_SERVER_LABEL = "Google (Calendar & Gmail)"

_ACCOUNT_PARAM_DESC = (
    "Optional account selector (email address, label, 'personal', or 'shared'). "
    "Omit on read tools to query all connected personal and shared household accounts."
)
_GMAIL_LINK_RE = re.compile(r"https://mail\.google\.com/[^\s<>\"')]+", re.IGNORECASE)
_FLIGHT_PAREN_RE = re.compile(r"\(([A-Z0-9]{2}\s?\d{2,4})\)")
_CONFIRMATION_RE = re.compile(
    r"(?:confirmation|record\s+locator|booking\s+(?:ref|code|number)|reservation\s+(?:code|number|#))[:#\s-]{1,8}([A-Z0-9]{5,8})\b",
    re.IGNORECASE,
)
_MSG_ID_RE = re.compile(r"^[A-Za-z0-9_-]{4,128}$")
_STRIP_BLOCK_TAGS_RE = re.compile(r"<(script|style|head|noscript|iframe|object|embed)\b[^>]*>.*?</\1>", re.IGNORECASE | re.DOTALL)
_STRIP_VOID_DANGEROUS_RE = re.compile(r"<(script|iframe|object|embed|form|base)\b[^>]*>", re.IGNORECASE)
_STRIP_EVENT_ATTR_RE = re.compile(r"""\s+on[a-z]+\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]+)""", re.IGNORECASE)
_JS_URI_RE = re.compile(r"""(href|src)\s*=\s*(["'])\s*javascript:[^"']*\2""", re.IGNORECASE)
_META_REFRESH_RE = re.compile(r"<meta\b[^>]*http-equiv\s*=\s*[\"']?refresh[\"']?[^>]*>", re.IGNORECASE)
_BLOCK_BREAK_RE = re.compile(r"</?(?:br|p|div|tr|li|h[1-6]|section|article|header|footer|table)\b[^>]*>", re.IGNORECASE)
_HTML_TAG_RE = re.compile(r"<[^>]+>")


def _build_event_email_query(ev: dict[str, Any]) -> str | None:
    """Derive a high-precision Gmail search query for a Google Calendar event."""
    title = " ".join(str(ev.get("summary") or "").strip().split())
    desc = str(ev.get("description") or "")
    m_flight = _FLIGHT_PAREN_RE.search(title)
    if m_flight:
        code = " ".join(m_flight.group(1).upper().split())
        compact = code.replace(" ", "")
        if compact != code:
            return f'"{code}" OR {compact}'
        return code
    m_conf = _CONFIRMATION_RE.search(desc)
    if m_conf:
        return m_conf.group(1).upper()
    if not title or title == "(No title)":
        return None
    cleaned = re.sub(r"^(?:flight\s+to|stay\s+at|reservation\s+at)\s+", "", title, flags=re.IGNORECASE).strip()
    return (cleaned or title)[:120]


def _relaxed_email_query(query: str) -> str | None:
    """Return a broader fallback Gmail query when an exact/quoted query returns zero hits."""
    raw = (query or "").strip()
    if not raw:
        return None
    cleaned = re.sub(r'["()\[\]]+', " ", raw)
    cleaned = re.sub(r"\b(?:OR|AND)\b", " ", cleaned)
    cleaned = re.sub(r"^(?:flight\s+to|stay\s+at|reservation\s+at)\s+", "", cleaned, flags=re.IGNORECASE)
    tokens = [t for t in cleaned.split() if len(t) >= 2]
    relaxed = " ".join(tokens[:6]).strip()
    if not relaxed or relaxed.lower() == raw.lower():
        return None
    return relaxed


def _html_to_clean_text(raw_html: str) -> str:
    """Convert email HTML into clean, readable plain text."""
    if not raw_html:
        return ""
    s = _STRIP_BLOCK_TAGS_RE.sub(" ", raw_html)
    s = _BLOCK_BREAK_RE.sub("\n", s)
    s = _HTML_TAG_RE.sub(" ", s)
    s = _html.unescape(s)
    lines = [" ".join(line.split()) for line in s.splitlines()]
    out_lines: list[str] = []
    blank_run = 0
    for line in lines:
        if not line:
            blank_run += 1
            if blank_run <= 1 and out_lines:
                out_lines.append("")
        else:
            blank_run = 0
            out_lines.append(line)
    return "\n".join(out_lines).strip()


def _sanitize_email_html(raw_html: str) -> str:
    """Defense-in-depth HTML sanitizer for rendering inside a strictly sandboxed iframe."""
    if not raw_html:
        return ""
    cleaned = _STRIP_BLOCK_TAGS_RE.sub("", raw_html)
    cleaned = _META_REFRESH_RE.sub("", cleaned)
    cleaned = _STRIP_VOID_DANGEROUS_RE.sub("", cleaned)
    cleaned = _STRIP_EVENT_ATTR_RE.sub("", cleaned)
    cleaned = _JS_URI_RE.sub(r'\1=\2#\2', cleaned)
    wrapper_style = (
        '<base target="_blank" rel="noopener noreferrer">'
        "<style>"
        "html,body{margin:0;padding:12px;background:#ffffff;color:#1c1917;"
        "font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;"
        "font-size:14px;line-height:1.5;word-break:break-word;overflow-wrap:anywhere;}"
        "img{max-width:100%!important;height:auto!important;}"
        "table{max-width:100%!important;}"
        "a{color:#b45309;}"
        "</style>"
    )
    if re.search(r"<head\b[^>]*>", cleaned, re.IGNORECASE):
        return re.sub(r"(<head\b[^>]*>)", rf"\1{wrapper_style}", cleaned, count=1, flags=re.IGNORECASE)
    return f"<!doctype html><html><head><meta charset=\"utf-8\">{wrapper_style}</head><body>{cleaned}</body></html>"


def build_gmail_message_url(thread_or_msg_id: str, account_email: str | None = None) -> str:
    """Build a direct Gmail deep link scoped to `account_email` via `authuser`."""
    ref = quote(str(thread_or_msg_id or "").strip(), safe="")
    if account_email and account_email.strip():
        return f"https://mail.google.com/mail/?authuser={quote(account_email.strip(), safe='')}#all/{ref}"
    return f"https://mail.google.com/mail/u/0/#all/{ref}"


def build_gmail_search_url(query: str, account_email: str | None = None) -> str | None:
    """Build a Gmail search deep link scoped to `account_email` for locating an event's email."""
    cleaned = " ".join((query or "").strip().split())
    if not cleaned or cleaned == "(No title)":
        return None
    encoded_q = quote(cleaned[:120], safe="")
    if account_email and account_email.strip():
        return f"https://mail.google.com/mail/?authuser={quote(account_email.strip(), safe='')}#search/{encoded_q}"
    return f"https://mail.google.com/mail/u/0/#search/{encoded_q}"


def _with_authuser(url: str, account_email: str | None) -> str:
    if not account_email or not account_email.strip() or "authuser=" in url.lower():
        return url
    sep = "&" if "?" in url else "?"
    return f"{url}{sep}authuser={quote(account_email.strip(), safe='')}"


def _extract_event_email_link(ev: dict[str, Any], account_email: str | None) -> tuple[str | None, bool]:
    """Return `(url, has_direct_email_link)` from Google Calendar metadata or Gmail search fallback."""
    src_url = str((ev.get("source") or {}).get("url") or "").strip()
    if src_url.lower().startswith("https://mail.google.com/"):
        return _with_authuser(src_url, account_email), True
    desc = str(ev.get("description") or "")
    m = _GMAIL_LINK_RE.search(desc)
    if m:
        return _with_authuser(m.group(0).rstrip(".,;:"), account_email), True
    title = str(ev.get("summary") or "").strip()
    return build_gmail_search_url(title, account_email), False


def _account_display_label(row: dict[str, Any]) -> str:
    label = str(row.get("label") or "").strip()
    email = str(row.get("account_email") or "").strip()
    scope = str(row.get("scope") or "personal").strip().lower()
    if scope != "personal":
        if label and email:
            return f"{label} ({email})"
        return label or email or f"Shared ({scope})"
    return email or "Google Calendar"


def _get_accessible_google_tokens(
    username: str | None,
    *,
    user_circles: list[str] | None = None,
) -> list[tuple[str, dict[str, Any]]]:
    """Return `(access_token, row)` pairs for the user's personal Google account plus accessible shared accounts."""
    if not username:
        return []
    pairs: list[tuple[str, dict[str, Any]]] = []
    seen_keys: set[str] = set()

    personal = get_valid_access_token(username, "google")
    if personal:
        tok, row = personal
        key = str(row.get("id") or row.get("account_email") or "personal").lower()
        seen_keys.add(key)
        pairs.append((tok, row))

    for tok, row in get_shared_connector_tokens("google", username=username, user_circles=user_circles):
        key = str(row.get("id") or row.get("account_email") or "").lower()
        if key and key in seen_keys:
            continue
        if key:
            seen_keys.add(key)
        pairs.append((tok, row))

    return pairs


def _select_google_accounts(
    pairs: list[tuple[str, dict[str, Any]]],
    requested: str | None,
    *,
    default_all: bool = True,
) -> list[tuple[str, dict[str, Any]]]:
    if not pairs:
        return []
    q = (requested or "").strip().lower()
    if not q:
        return pairs if default_all else [pairs[0]]

    matched: list[tuple[str, dict[str, Any]]] = []
    for tok, row in pairs:
        scope = str(row.get("scope") or "personal").strip().lower()
        email = str(row.get("account_email") or "").strip().lower()
        label = str(row.get("label") or "").strip().lower()
        if q == "personal" and scope == "personal":
            matched.append((tok, row))
        elif q in ("shared", "family", "household") and scope != "personal":
            matched.append((tok, row))
        elif q == scope and scope != "personal":
            matched.append((tok, row))
        elif email and (q == email or q in email):
            matched.append((tok, row))
        elif label and (q == label or q in label):
            matched.append((tok, row))
    if matched:
        return matched if default_all else [matched[0]]
    return pairs if default_all else [pairs[0]]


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
                    "account": {"type": "string", "description": _ACCOUNT_PARAM_DESC},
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
                "Create a new event on a connected personal or shared household Google Calendar. "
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
                    "account": {"type": "string", "description": _ACCOUNT_PARAM_DESC},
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
            description="Search connected personal and shared household Gmail inboxes using standard Gmail search syntax.",
            input_schema={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Gmail search query (e.g. 'from:vet subject:Buddy' or 'label:Krakari').",
                    },
                    "max_results": {
                        "type": "integer",
                        "description": "Maximum messages to return (default 6, max 15).",
                    },
                    "account": {"type": "string", "description": _ACCOUNT_PARAM_DESC},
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
                    "account": {"type": "string", "description": _ACCOUNT_PARAM_DESC},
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
                "Create a draft email in a connected personal or shared household Gmail (never sends automatically). "
                "Requires explicit user confirmation before executing."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "to": {"type": "string", "description": "Recipient email address."},
                    "subject": {"type": "string", "description": "Email subject line."},
                    "body": {"type": "string", "description": "Plain-text body of the draft email."},
                    "account": {"type": "string", "description": _ACCOUNT_PARAM_DESC},
                },
                "required": ["to", "subject", "body"],
            },
            requires_confirmation=True,
        ),
    ]


def get_connector_tools_for_user(
    username: str | None,
    *,
    user_circles: list[str] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, DiscoveredMCPTool], str]:
    """Return `(openai_tools, tool_map, system_prompt_snippet)` for personal + accessible shared Google accounts."""
    pairs = _get_accessible_google_tokens(username, user_circles=user_circles)
    if not pairs:
        return [], {}, ""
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
    acct_descs: list[str] = []
    for _, row in pairs:
        scope = str(row.get("scope") or "personal").lower()
        email = row.get("account_email") or username
        label = str(row.get("label") or "").strip()
        if scope == "personal":
            acct_descs.append(f"Personal ({email})")
        else:
            lbl = f'"{label}" ' if label else ""
            acct_descs.append(f"Shared [{scope}] {lbl}({email})")
    prompt = (
        f"Connected Google Accounts (Calendar & Gmail): {', '.join(acct_descs)}. "
        "Use `connector__google__list_calendar_events` for live schedule questions and "
        "`connector__google__search_gmail` / `connector__google__read_gmail_message` for email lookups "
        "(pass optional `account` to narrow to 'personal', 'shared', or a specific email). "
        "When referencing an email or calendar event that includes `gmail_url`, `email_url`, or `html_link`, "
        "include a clickable markdown link so the user can open it directly. "
        "Creating a calendar event or Gmail draft will automatically prompt the user for confirmation."
    )
    return openai_tools, tool_map, prompt


def _b64url_decode_text(data: str | None) -> str:
    if not data:
        return ""
    padded = data + "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(padded).decode("utf-8", errors="replace")


def _extract_gmail_parts(payload: dict[str, Any]) -> tuple[str, str, list[dict[str, Any]]]:
    """Extract `(plain_text, html_text, attachments)` from a Gmail MIME payload."""
    plain_chunks: list[str] = []
    html_chunks: list[str] = []
    attachments: list[dict[str, Any]] = []

    def _walk(node: dict[str, Any]) -> None:
        mime = (node.get("mimeType") or "").lower()
        filename = str(node.get("filename") or "").strip()
        body = node.get("body") or {}
        if filename:
            attachments.append(
                {
                    "filename": filename,
                    "mime_type": mime or "application/octet-stream",
                    "size": int(body.get("size") or 0),
                }
            )
        data = body.get("data")
        if mime == "text/plain" and data and not filename:
            plain_chunks.append(_b64url_decode_text(data))
        elif mime == "text/html" and data and not filename:
            html_chunks.append(_b64url_decode_text(data))
        for part in node.get("parts") or []:
            _walk(part)
        if not node.get("parts") and data and not filename and mime not in ("text/plain", "text/html"):
            if "html" in mime:
                html_chunks.append(_b64url_decode_text(data))
            elif mime.startswith("text/"):
                plain_chunks.append(_b64url_decode_text(data))

    _walk(payload or {})
    plain_text = "\n\n".join(c.strip() for c in plain_chunks if c and c.strip()).strip()
    html_text = "\n".join(c for c in html_chunks if c and c.strip()).strip()
    if not plain_text and html_text:
        plain_text = _html_to_clean_text(html_text)
    return plain_text, html_text, attachments


def _decode_gmail_body(payload: dict[str, Any]) -> str:
    """Extract readable plain-text body from a Gmail message payload."""
    plain_text, _, _ = _extract_gmail_parts(payload)
    return plain_text


def get_google_calendar_today(
    username: str | None,
    reference_date: date | None = None,
    days_ahead: int = 2,
    timeout: float = 3.5,
    user_circles: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Fetch upcoming Google Calendar events across personal + shared household accounts."""
    pairs = _get_accessible_google_tokens(username, user_circles=user_circles)
    if not pairs:
        return []
    ref = reference_date or date.today()
    time_min = datetime(ref.year, ref.month, ref.day, 0, 0, 0, tzinfo=timezone.utc).isoformat()
    time_max = (datetime(ref.year, ref.month, ref.day, 23, 59, 59, tzinfo=timezone.utc) + timedelta(days=days_ahead)).isoformat()

    out: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str]] = set()
    for access_token, row in pairs:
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
                logger.warning("Google Calendar briefing fetch returned %s for %s", resp.status_code, row.get("account_email") or username)
                continue
            items = resp.json().get("items") or []
        except Exception as exc:
            logger.warning("Google Calendar briefing fetch failed for %s: %s", row.get("account_email") or username, exc)
            continue

        source_label = _account_display_label(row)
        acct_email = row.get("account_email")
        for ev in items:
            start_obj = ev.get("start") or {}
            end_obj = ev.get("end") or {}
            start_val = start_obj.get("dateTime") or start_obj.get("date") or ""
            end_val = end_obj.get("dateTime") or end_obj.get("date") or ""
            title = ev.get("summary") or "(No title)"
            dedupe_key = (title.strip().lower(), str(start_val))
            if dedupe_key in seen_keys:
                continue
            seen_keys.add(dedupe_key)
            html_link = str(ev.get("htmlLink") or "").strip() or None
            email_url, has_direct_email = _extract_event_email_link(ev, acct_email)
            email_query = _build_event_email_query(ev)
            out.append(
                {
                    "id": ev.get("id") or "",
                    "title": title,
                    "summary": title,
                    "start": start_val,
                    "end": end_val,
                    "all_day": bool(start_obj.get("date") and not start_obj.get("dateTime")),
                    "location": ev.get("location") or "",
                    "source": source_label,
                    "account_email": acct_email,
                    "html_link": html_link,
                    "email_url": email_url,
                    "has_direct_email": has_direct_email,
                    "email_query": email_query,
                }
            )
    out.sort(key=lambda item: str(item.get("start") or ""))
    return out


def _test_google_token_pair(token_pair: tuple[str, dict[str, Any]] | None) -> dict[str, Any]:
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
        "scope": row.get("scope") or "personal",
        "label": row.get("label"),
        "calendar_summary": cal.get("summary") or "Primary Calendar",
        "timezone": cal.get("timeZone"),
    }


def test_google_connector(username: str) -> dict[str, Any]:
    """Verify the user's personal Google connector token works against Calendar API."""
    return _test_google_token_pair(get_valid_access_token(username, "google"))


def test_google_connector_by_id(connector_id: str) -> dict[str, Any]:
    """Verify any personal or shared Google connector token by UUID against Calendar API."""
    return _test_google_token_pair(get_valid_access_token_by_id(connector_id))


def call_connector_tool(
    *,
    server_name: str,
    tool_name: str,
    arguments: dict[str, Any],
    current_user: str,
    user_circles: list[str] | None = None,
) -> dict[str, Any]:
    """Execute a native connector tool using accessible personal and/or shared Google OAuth2 tokens."""
    if server_name != CONNECTOR_SERVER_NAME:
        return {"ok": False, "is_error": True, "error": f"Unknown connector server: {server_name}"}

    pairs = _get_accessible_google_tokens(current_user, user_circles=user_circles)
    if not pairs:
        return {
            "ok": False,
            "is_error": True,
            "error": "No Google account is connected or needs reconnection in Settings -> Connectors (or Admin -> Shared Accounts).",
        }
    requested_account = str(arguments.get("account") or "").strip() or None

    if tool_name == "list_calendar_events":
        selected = _select_google_accounts(pairs, requested_account, default_all=True)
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

        events: list[dict[str, Any]] = []
        last_err: str | None = None
        for access_token, row in selected:
            resp = httpx.get(
                f"{GOOGLE_CALENDAR_API}/calendars/primary/events",
                headers={"Authorization": f"Bearer {access_token}"},
                params=params,
                timeout=15.0,
                follow_redirects=False,
            )
            if resp.status_code >= 400:
                last_err = f"Calendar API error ({resp.status_code})"
                continue
            acct_email = row.get("account_email")
            acct_scope = str(row.get("scope") or "personal")
            for e in resp.json().get("items") or []:
                email_url, has_direct_email = _extract_event_email_link(e, acct_email)
                events.append(
                    {
                        "id": e.get("id"),
                        "summary": e.get("summary") or "(No title)",
                        "start": (e.get("start") or {}).get("dateTime") or (e.get("start") or {}).get("date"),
                        "end": (e.get("end") or {}).get("dateTime") or (e.get("end") or {}).get("date"),
                        "location": e.get("location"),
                        "description": (e.get("description") or "")[:300],
                        "html_link": e.get("htmlLink"),
                        "email_url": email_url,
                        "has_direct_email": has_direct_email,
                        "account_email": acct_email,
                        "account_scope": acct_scope,
                    }
                )
        if not events and last_err:
            return {"ok": False, "is_error": True, "error": last_err}
        events.sort(key=lambda ev: str(ev.get("start") or ""))
        return {"ok": True, "events": events[:max_res], "count": min(len(events), max_res)}

    if tool_name == "create_calendar_event":
        access_token, row = _select_google_accounts(pairs, requested_account, default_all=False)[0]
        headers = {"Authorization": f"Bearer {access_token}"}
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
            "account_email": row.get("account_email"),
        }

    if tool_name == "search_gmail":
        selected = _select_google_accounts(pairs, requested_account, default_all=True)
        query = str(arguments.get("query") or "").strip()
        max_res = max(1, min(int(arguments.get("max_results") or 6), 15))
        per_acct_max = max(2, max_res)
        summaries: list[dict[str, Any]] = []
        last_err = None
        for access_token, row in selected:
            headers = {"Authorization": f"Bearer {access_token}"}
            resp = httpx.get(
                f"{GOOGLE_GMAIL_API}/users/me/messages",
                headers=headers,
                params={"q": query, "maxResults": per_acct_max},
                timeout=15.0,
                follow_redirects=False,
            )
            if resp.status_code >= 400:
                last_err = f"Gmail search error ({resp.status_code})"
                continue
            msg_refs = resp.json().get("messages") or []
            acct_email = row.get("account_email")
            acct_scope = str(row.get("scope") or "personal")
            for ref in msg_refs[:per_acct_max]:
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
                        "thread_id": m.get("threadId") or mid,
                        "subject": hdrs.get("subject", "(No subject)"),
                        "from": hdrs.get("from", ""),
                        "date": hdrs.get("date", ""),
                        "snippet": m.get("snippet", ""),
                        "gmail_url": build_gmail_message_url(str(m.get("threadId") or mid), acct_email),
                        "account_email": acct_email,
                        "account_scope": acct_scope,
                    }
                )
        if not summaries and last_err:
            return {"ok": False, "is_error": True, "error": last_err}
        return {"ok": True, "messages": summaries[:max_res], "count": min(len(summaries), max_res)}

    if tool_name == "read_gmail_message":
        mid = str(arguments.get("message_id") or "").strip()
        if not mid or "/" in mid or ".." in mid:
            return {"ok": False, "is_error": True, "error": "Valid message_id is required."}
        selected = _select_google_accounts(pairs, requested_account, default_all=True)
        last_status = 404
        for access_token, row in selected:
            resp = httpx.get(
                f"{GOOGLE_GMAIL_API}/users/me/messages/{mid}",
                headers={"Authorization": f"Bearer {access_token}"},
                params={"format": "full"},
                timeout=15.0,
                follow_redirects=False,
            )
            if resp.status_code >= 400:
                last_status = resp.status_code
                continue
            m = resp.json()
            hdrs = {h["name"].lower(): h["value"] for h in (m.get("payload", {}).get("headers") or [])}
            text = _decode_gmail_body(m.get("payload") or {})
            return {
                "ok": True,
                "message_id": mid,
                "thread_id": m.get("threadId") or mid,
                "subject": hdrs.get("subject", ""),
                "from": hdrs.get("from", ""),
                "date": hdrs.get("date", ""),
                "body": text[:6000],
                "gmail_url": build_gmail_message_url(str(m.get("threadId") or mid), row.get("account_email")),
                "account_email": row.get("account_email"),
            }
        return {"ok": False, "is_error": True, "error": f"Gmail read error ({last_status})"}

    if tool_name == "create_gmail_draft":
        access_token, row = _select_google_accounts(pairs, requested_account, default_all=False)[0]
        headers = {"Authorization": f"Bearer {access_token}"}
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
        return {
            "ok": True,
            "draft_id": draft.get("id"),
            "to": to_addr,
            "subject": subject,
            "account_email": row.get("account_email"),
        }

    return {"ok": False, "is_error": True, "error": f"Unknown Google connector tool: {tool_name}"}


# ---------------------------------------------------------------------------
# Direct In-App Email Viewer Helpers (mobile + desktop friendly, no Gmail redirect)
# ---------------------------------------------------------------------------


def _fetch_gmail_message_full(
    access_token: str,
    row: dict[str, Any],
    message_id: str,
    *,
    timeout: float = 12.0,
) -> dict[str, Any] | None:
    resp = httpx.get(
        f"{GOOGLE_GMAIL_API}/users/me/messages/{message_id}",
        headers={"Authorization": f"Bearer {access_token}"},
        params={"format": "full"},
        timeout=timeout,
        follow_redirects=False,
    )
    if resp.status_code >= 400:
        return None
    m = resp.json()
    hdrs = {h["name"].lower(): h["value"] for h in (m.get("payload", {}).get("headers") or [])}
    plain_text, raw_html, attachments = _extract_gmail_parts(m.get("payload") or {})
    acct_email = row.get("account_email")
    thread_id = str(m.get("threadId") or message_id)
    return {
        "message_id": message_id,
        "thread_id": thread_id,
        "subject": hdrs.get("subject", "(No subject)"),
        "from": hdrs.get("from", ""),
        "to": hdrs.get("to", ""),
        "date": hdrs.get("date", ""),
        "snippet": _html.unescape(str(m.get("snippet") or "")),
        "body_text": plain_text[:40000],
        "body_html": _sanitize_email_html(raw_html)[:120000] if raw_html else None,
        "attachments": attachments[:12],
        "gmail_url": build_gmail_message_url(thread_id, acct_email),
        "account_email": acct_email,
        "account_scope": str(row.get("scope") or "personal"),
        "account_label": _account_display_label(row),
    }


def lookup_gmail_for_user(
    username: str | None,
    *,
    query: str,
    fallback_query: str | None = None,
    account: str | None = None,
    max_results: int = 5,
    user_circles: list[str] | None = None,
) -> dict[str, Any]:
    """Search connected personal/shared Gmail accounts and return matching metadata + top full email."""
    pairs = _get_accessible_google_tokens(username, user_circles=user_circles)
    if not pairs:
        return {"ok": False, "error": "No connected Google account found.", "matches": [], "active_message": None}

    selected = _select_google_accounts(pairs, account, default_all=True)
    limit = max(1, min(int(max_results or 5), 8))

    candidate_queries: list[str] = []
    for candidate in (query, fallback_query, _relaxed_email_query(query), _relaxed_email_query(fallback_query or "")):
        cleaned = " ".join((candidate or "").strip().split())
        if cleaned and cleaned.lower() not in {c.lower() for c in candidate_queries}:
            candidate_queries.append(cleaned[:160])

    if not candidate_queries:
        return {"ok": False, "error": "Search query is required.", "matches": [], "active_message": None}

    matches: list[dict[str, Any]] = []
    top_pair: tuple[str, dict[str, Any], str] | None = None
    query_used = candidate_queries[0]
    last_err: str | None = None

    for q_try in candidate_queries:
        query_used = q_try
        found_for_query: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        for access_token, row in selected:
            headers = {"Authorization": f"Bearer {access_token}"}
            try:
                resp = httpx.get(
                    f"{GOOGLE_GMAIL_API}/users/me/messages",
                    headers=headers,
                    params={"q": q_try, "maxResults": limit},
                    timeout=10.0,
                    follow_redirects=False,
                )
            except Exception as exc:
                last_err = f"Gmail search failed: {exc}"
                continue
            if resp.status_code >= 400:
                last_err = f"Gmail search returned HTTP {resp.status_code}"
                continue
            msg_refs = resp.json().get("messages") or []
            acct_email = row.get("account_email")
            acct_scope = str(row.get("scope") or "personal")
            acct_label = _account_display_label(row)
            for ref in msg_refs[:limit]:
                mid = str(ref.get("id") or "").strip()
                if not mid or mid in seen_ids:
                    continue
                seen_ids.add(mid)
                try:
                    m_resp = httpx.get(
                        f"{GOOGLE_GMAIL_API}/users/me/messages/{mid}",
                        headers=headers,
                        params={"format": "metadata", "metadataHeaders": ["From", "To", "Subject", "Date"]},
                        timeout=8.0,
                        follow_redirects=False,
                    )
                except Exception:
                    continue
                if m_resp.status_code != 200:
                    continue
                m = m_resp.json()
                hdrs = {h["name"].lower(): h["value"] for h in (m.get("payload", {}).get("headers") or [])}
                thread_id = str(m.get("threadId") or mid)
                found_for_query.append(
                    {
                        "message_id": mid,
                        "thread_id": thread_id,
                        "subject": hdrs.get("subject", "(No subject)"),
                        "from": hdrs.get("from", ""),
                        "to": hdrs.get("to", ""),
                        "date": hdrs.get("date", ""),
                        "snippet": _html.unescape(str(m.get("snippet") or "")),
                        "gmail_url": build_gmail_message_url(thread_id, acct_email),
                        "account_email": acct_email,
                        "account_scope": acct_scope,
                        "account_label": acct_label,
                    }
                )
                if top_pair is None:
                    top_pair = (access_token, row, mid)
                if len(found_for_query) >= limit:
                    break
            if len(found_for_query) >= limit:
                break
        if found_for_query:
            matches = found_for_query
            break

    if not matches:
        return {
            "ok": True if last_err is None else False,
            "query_used": query_used,
            "account_email": selected[0][1].get("account_email") if len(selected) == 1 else None,
            "matches": [],
            "active_message": None,
            **({"error": last_err} if last_err else {}),
        }

    active_message = None
    if top_pair is not None:
        active_message = _fetch_gmail_message_full(top_pair[0], top_pair[1], top_pair[2])

    return {
        "ok": True,
        "query_used": query_used,
        "account_email": matches[0].get("account_email"),
        "matches": matches,
        "active_message": active_message,
    }


def read_gmail_message_for_user(
    username: str | None,
    *,
    message_id: str,
    account: str | None = None,
    user_circles: list[str] | None = None,
) -> dict[str, Any]:
    """Read a specific Gmail message from the user's connected personal/shared accounts."""
    mid = (message_id or "").strip()
    if not _MSG_ID_RE.match(mid):
        return {"ok": False, "error": "Invalid Gmail message ID."}
    pairs = _get_accessible_google_tokens(username, user_circles=user_circles)
    if not pairs:
        return {"ok": False, "error": "No connected Google account found."}
    selected = _select_google_accounts(pairs, account, default_all=True)
    for access_token, row in selected:
        msg = _fetch_gmail_message_full(access_token, row, mid)
        if msg is not None:
            return {"ok": True, "message": msg}
    return {"ok": False, "error": "Email not found in your connected Google accounts."}
