import re
from datetime import date, timedelta
from typing import Any

from app.db import get_conn
from app.mcp_client import get_mcp_manager
from app.services.entities import list_core_entities
from app.services.connectors import get_all_connector_briefing_events
from app.services.gmail_sync import list_pending_gmail_suggestions
from app.services.household import shared_circles_for_sql
from app.services.kitchen import list_pantry_items
from app.services.tasks import list_tasks

MONTH_MAP = {
    "jan": 1,
    "january": 1,
    "feb": 2,
    "february": 2,
    "mar": 3,
    "march": 3,
    "apr": 4,
    "april": 4,
    "may": 5,
    "jun": 6,
    "june": 6,
    "jul": 7,
    "july": 7,
    "aug": 8,
    "august": 8,
    "sep": 9,
    "sept": 9,
    "september": 9,
    "oct": 10,
    "october": 10,
    "nov": 11,
    "november": 11,
    "dec": 12,
    "december": 12,
}

EXPIRY_PATTERN = re.compile(
    r"(?:expires?|valid\s+(?:through|until)|due(?:\s+around|\s+by)?)\s+"
    r"(?P<date>\d{4}-\d{2}-\d{2}|[A-Za-z]{3,9}\s+\d{1,2},?\s+\d{4}|[A-Za-z]{3,9}\s+\d{4})",
    re.IGNORECASE,
)

INTERVAL_MONTHS_PATTERN = re.compile(
    r"every\s+(?P<months>\d{1,2})\s+months?",
    re.IGNORECASE,
)


def parse_fuzzy_date(raw: str) -> date | None:
    cleaned = raw.strip().replace(",", "")
    if not cleaned:
        return None

    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", cleaned):
        try:
            return date.fromisoformat(cleaned)
        except ValueError:
            return None

    parts = cleaned.split()
    if len(parts) == 3:
        month = MONTH_MAP.get(parts[0].lower())
        if month and parts[1].isdigit() and parts[2].isdigit():
            try:
                return date(int(parts[2]), month, int(parts[1]))
            except ValueError:
                return None

    if len(parts) == 2:
        month = MONTH_MAP.get(parts[0].lower())
        if month and parts[1].isdigit():
            try:
                return date(int(parts[1]), month, 1)
            except ValueError:
                return None

    return None


def _next_birthday(birth: date, today: date) -> date:
    try:
        candidate = birth.replace(year=today.year)
    except ValueError:
        candidate = date(today.year, 2, 28)
    if candidate < today:
        try:
            candidate = birth.replace(year=today.year + 1)
        except ValueError:
            candidate = date(today.year + 1, 2, 28)
    return candidate


def _collect_upcoming_insights(
    today: date,
    current_user: str | None = None,
    user_circles: list[str] | None = None,
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    seen_keys: set[str] = set()
    allowed_circles = shared_circles_for_sql(user_circles)

    def _add(item: dict[str, Any], dedupe_key: str) -> None:
        key = dedupe_key.lower()
        if key not in seen_keys:
            seen_keys.add(key)
            items.append(item)

    with get_conn() as conn:
        # 1. Explicit upcoming scheduled events in the next 90 days
        future_rows = conn.execute(
            """
            SELECT e.id, e.document_id, e.event_date, e.title, e.category,
                   e.people, e.entities, e.provider_or_location
            FROM events e
            LEFT JOIN documents d ON d.id = e.document_id
            WHERE e.event_date >= %s
              AND e.event_date <= %s
              AND (d.id IS NULL OR COALESCE(d.domain, 'household') = 'household')
              AND (
                  d.id IS NULL
                  OR d.visibility = ANY(%s::text[])
                  OR (%s::text IS NOT NULL AND lower(COALESCE(d.owner_user, d.ingested_by, '')) = lower(%s))
              )
            ORDER BY e.event_date ASC
            LIMIT 6
            """,
            (today, today + timedelta(days=90), allowed_circles, current_user, current_user),
        ).fetchall()

        for row in future_rows:
            days_away = (row["event_date"] - today).days
            doc_id_str = str(row["document_id"]) if row["document_id"] else None
            dedupe = (
                f"doc:{doc_id_str}:{row['event_date'].year}-{row['event_date'].month}"
                if doc_id_str
                else f"event:{row['id']}"
            )
            _add(
                {
                    "kind": "upcoming_event",
                    "title": row["title"],
                    "subtitle": row["provider_or_location"] or (row["category"] or "").replace("_", " ").title(),
                    "due_date": row["event_date"].isoformat(),
                    "days_until": days_away,
                    "entity": (row["entities"] or row["people"] or [None])[0],
                    "document_id": doc_id_str,
                    "event_id": str(row["id"]),
                },
                dedupe,
            )

        # 2. Entity standing attributes (birthdays, expirations, renewals)
        entity_rows = conn.execute(
            """
            SELECT id, entity_type, canonical_name, attributes
            FROM entities
            WHERE attributes <> '{}'::jsonb
            ORDER BY is_core DESC, canonical_name ASC
            """
        ).fetchall()

        for ent in entity_rows:
            attrs = ent["attributes"] or {}
            for key, val in attrs.items():
                if not isinstance(val, str):
                    continue
                low_key = key.lower()
                parsed = parse_fuzzy_date(val)
                if not parsed:
                    continue

                if "birth" in low_key:
                    nxt = _next_birthday(parsed, today)
                    days_away = (nxt - today).days
                    if 0 <= days_away <= 45:
                        _add(
                            {
                                "kind": "birthday",
                                "title": f"{ent['canonical_name']}'s birthday",
                                "subtitle": f"Coming up on {nxt.strftime('%b %d')}",
                                "due_date": nxt.isoformat(),
                                "days_until": days_away,
                                "entity": ent["canonical_name"],
                                "entity_id": str(ent["id"]),
                            },
                            f"bday:{ent['canonical_name']}",
                        )
                elif any(tok in low_key for tok in ("expir", "renew", "due", "next")):
                    days_away = (parsed - today).days
                    if -30 <= days_away <= 365:
                        label = key.replace("_", " ").title()
                        _add(
                            {
                                "kind": "expiring",
                                "title": f"{ent['canonical_name']}: {label}",
                                "subtitle": f"Due {parsed.strftime('%b %d, %Y')}",
                                "due_date": parsed.isoformat(),
                                "days_until": days_away,
                                "entity": ent["canonical_name"],
                                "entity_id": str(ent["id"]),
                            },
                            f"attr:{ent['canonical_name']}:{low_key}",
                        )

        # 3. Expiration / due-date hints inside recent events & documents
        hint_rows = conn.execute(
            r"""
            SELECT e.id, e.document_id, e.event_date, e.title, e.details,
                   e.people, e.entities, d.raw_text, d.title AS document_title
            FROM events e
            LEFT JOIN documents d ON d.id = e.document_id
            WHERE (d.id IS NULL OR COALESCE(d.domain, 'household') = 'household')
              AND (
                  d.id IS NULL
                  OR d.visibility = ANY(%s::text[])
                  OR (%s::text IS NOT NULL AND lower(COALESCE(d.owner_user, d.ingested_by, '')) = lower(%s))
              )
              AND (
                  COALESCE(e.details, '') ~* '(expires?|valid[[:space:]]+(through|until)|due|every[[:space:]]+[0-9]+[[:space:]]+months?)'
                  OR COALESCE(d.raw_text, '') ~* '(expires?|valid[[:space:]]+(through|until)|next[[:space:]]+replacement[[:space:]]+due)'
              )
            ORDER BY e.event_date DESC
            LIMIT 25
            """,
            (allowed_circles, current_user, current_user),
        ).fetchall()

        for row in hint_rows:
            blob = " ".join(part for part in [row["details"] or "", row["raw_text"] or ""] if part)
            match = EXPIRY_PATTERN.search(blob)
            if match:
                parsed = parse_fuzzy_date(match.group("date"))
                if parsed:
                    days_away = (parsed - today).days
                    if -30 <= days_away <= 730:
                        primary_entity = (row["entities"] or row["people"] or [None])[0]
                        doc_id_str = str(row["document_id"]) if row["document_id"] else None
                        dedupe = (
                            f"doc:{doc_id_str}:{parsed.year}-{parsed.month}"
                            if doc_id_str
                            else f"hint:{row['title']}:{parsed.year}-{parsed.month}"
                        )
                        _add(
                            {
                                "kind": "expiring",
                                "title": row["document_title"] or row["title"],
                                "subtitle": f"Expires / due {parsed.strftime('%b %Y')}",
                                "due_date": parsed.isoformat(),
                                "days_until": days_away,
                                "entity": primary_entity,
                                "document_id": doc_id_str,
                                "event_id": str(row["id"]),
                            },
                            dedupe,
                        )
                        continue

            interval_match = INTERVAL_MONTHS_PATTERN.search(blob)
            if interval_match and row["event_date"]:
                months = int(interval_match.group("months"))
                if 1 <= months <= 24:
                    est_due = row["event_date"] + timedelta(days=months * 30)
                    days_away = (est_due - today).days
                    if -60 <= days_away <= 120:
                        _add(
                            {
                                "kind": "recurring",
                                "title": row["title"],
                                "subtitle": f"Last done {row['event_date'].strftime('%b %Y')} ({months}-mo interval)",
                                "due_date": est_due.isoformat(),
                                "days_until": days_away,
                                "entity": (row["entities"] or row["people"] or [None])[0],
                                "document_id": str(row["document_id"]) if row["document_id"] else None,
                                "event_id": str(row["id"]),
                            },
                            f"recur:{row['title']}",
                        )

    items.sort(key=lambda x: (x.get("days_until") is None, x.get("days_until", 9999)))
    return items[:6]


def _collect_recent_events(
    today: date,
    limit: int = 5,
    current_user: str | None = None,
    user_circles: list[str] | None = None,
) -> list[dict[str, Any]]:
    allowed_circles = shared_circles_for_sql(user_circles)
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT
                e.id,
                e.document_id,
                e.event_date,
                e.date_precision,
                e.people,
                e.entities,
                e.category,
                e.title,
                e.provider_or_location,
                e.details,
                d.title AS document_title,
                d.s3_key,
                COALESCE(d.visibility, 'household') AS visibility
            FROM events e
            LEFT JOIN documents d ON d.id = e.document_id
            WHERE e.event_date <= %s
              AND (d.id IS NULL OR COALESCE(d.domain, 'household') = 'household')
              AND (
                  d.id IS NULL
                  OR d.visibility = ANY(%s::text[])
                  OR (%s::text IS NOT NULL AND lower(COALESCE(d.owner_user, d.ingested_by, '')) = lower(%s))
              )
            ORDER BY e.event_date DESC, e.created_at DESC
            LIMIT %s
            """,
            (today, allowed_circles, current_user, current_user, limit),
        ).fetchall()

    results: list[dict[str, Any]] = []
    for r in rows:
        item = dict(r)
        if item.get("document_id") and item.get("s3_key"):
            item["file_url"] = f"/api/documents/{item['document_id']}/file"
        results.append(item)
    return results


def _build_suggested_prompts(today: date) -> list[dict[str, Any]]:
    core = list_core_entities()
    prompts: list[dict[str, Any]] = []

    people = [e for e in core if e["entity_type"] == "person"]
    pets = [e for e in core if e["entity_type"] == "pet"]
    vehicles = [e for e in core if e["entity_type"] == "vehicle"]

    for person in people[:2]:
        name = person["canonical_name"]
        prompts.append(
            {
                "label": f"{name}'s last doctor visit",
                "prompt": f"When was the last time {name} went to the doctor?",
                "entity": name,
                "category": "medical",
            }
        )

    for pet in pets[:2]:
        name = pet["canonical_name"]
        prompts.append(
            {
                "label": f"{name}'s vet history",
                "prompt": f"Summarize {name}'s recent vet visits and vaccine expirations.",
                "entity": name,
                "category": "pet",
            }
        )

    if vehicles:
        veh = vehicles[0]["canonical_name"]
        prompts.append(
            {
                "label": f"{today.year} {veh} service",
                "prompt": f"What maintenance did we do on {veh} in {today.year} and what did it cost?",
                "entity": veh,
                "category": "car",
            }
        )
    else:
        prompts.append(
            {
                "label": f"{today.year} car maintenance",
                "prompt": f"What car maintenance did we do in {today.year} and how much did it cost?",
                "category": "car",
            }
        )

    prompts.append(
        {
            "label": "Home filter & paint specs",
            "prompt": "What furnace filter size and living room paint color do we use?",
            "category": "home",
        }
    )

    return prompts[:6]


def _build_daily_briefing(
    *,
    current_user: str | None,
    open_tasks: list[dict[str, Any]],
    expiring_pantry: list[dict[str, Any]],
    upcoming: list[dict[str, Any]],
    calendar_today: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    name = (current_user or "there").strip()
    cal_items = calendar_today or []
    due_soon_tasks = [t for t in open_tasks if t.get("due_at")]
    parts: list[str] = []
    if cal_items:
        c = len(cal_items)
        parts.append(f"{c} calendar event{'s' if c != 1 else ''} coming up")
    if open_tasks:
        n = len(open_tasks)
        parts.append(f"{n} open task{'s' if n != 1 else ''}" + (f" ({len(due_soon_tasks)} with deadlines)" if due_soon_tasks else ""))
    if expiring_pantry:
        names = [p["name"] for p in expiring_pantry[:2]]
        joined = " and ".join(names)
        extra = f" (+{len(expiring_pantry) - 2} more)" if len(expiring_pantry) > 2 else ""
        parts.append(f"eat soon: {joined}{extra}")
    if upcoming and upcoming[0].get("days_until") is not None and upcoming[0]["days_until"] <= 14:
        parts.append(f"coming up: {upcoming[0]['title']}")

    if parts:
        headline = f"Hey {name} — " + "; ".join(parts) + "."
    else:
        headline = f"Hey {name} — everything looks calm and caught up today."

    return {
        "user": name,
        "headline": headline,
        "counts": {
            "calendar_today": len(cal_items),
            "open_tasks": len(open_tasks),
            "expiring_pantry": len(expiring_pantry),
            "upcoming_events": len(upcoming),
        },
    }


def get_insights(
    reference_date: date | None = None,
    current_user: str | None = None,
    user_circles: list[str] | None = None,
) -> dict[str, Any]:
    today = reference_date or date.today()
    upcoming = _collect_upcoming_insights(today, current_user=current_user, user_circles=user_circles)
    recent_events = _collect_recent_events(today, current_user=current_user, user_circles=user_circles)
    suggested_prompts = _build_suggested_prompts(today)

    # Rank active user's assigned tasks first, followed by shared household tasks
    raw_tasks = list_tasks(
        current_user=current_user,
        user_circles=user_circles,
        status="open",
        limit=12,
    )
    if current_user:
        raw_tasks.sort(
            key=lambda t: (
                0 if (t.get("assignee") or "").lower() == current_user.lower() else 1,
                0 if t.get("due_at") else 1,
                str(t.get("due_at") or "9999"),
            )
        )
    open_tasks = raw_tasks[:6]

    expiring_pantry = list_pantry_items(
        current_user=current_user,
        user_circles=user_circles,
        expiring_within_days=7,
        limit=8,
    )

    try:
        mcp_cal = get_mcp_manager().get_today_calendar_events(
            username=current_user,
            user_circles=user_circles,
            reference_date=today,
        )
    except Exception:
        mcp_cal = []

    try:
        connector_cal = get_all_connector_briefing_events(
            username=current_user,
            reference_date=today,
            user_circles=user_circles,
        )
    except Exception:
        connector_cal = []

    seen_cal: set[tuple[str, str]] = set()
    calendar_today: list[dict[str, Any]] = []
    for ev in [*connector_cal, *mcp_cal]:
        key = (str(ev.get("title") or ev.get("summary") or "").lower(), str(ev.get("start") or ""))
        if key not in seen_cal:
            seen_cal.add(key)
            calendar_today.append(ev)

    try:
        gmail_suggestions = list_pending_gmail_suggestions(
            current_user,
            user_circles=user_circles,
            limit=8,
        )
    except Exception:
        gmail_suggestions = []

    briefing = _build_daily_briefing(
        current_user=current_user,
        open_tasks=open_tasks,
        expiring_pantry=expiring_pantry,
        upcoming=upcoming,
        calendar_today=calendar_today,
    )

    return {
        "upcoming": upcoming,
        "recent_events": recent_events,
        "suggested_prompts": suggested_prompts,
        "open_tasks": open_tasks,
        "expiring_pantry": expiring_pantry,
        "calendar_today": calendar_today,
        "gmail_suggestions": gmail_suggestions,
        "briefing": briefing,
    }
