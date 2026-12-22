"""Phase 2B — Actionable Tasks, Deadlines & Open Loops service.

Supports circle-scoped visibility (`household`, `parents`, `private`, etc.),
optional due/remind dates, snoozing, lightweight checklists, recurrence, and
links back to source documents, entities, or chat threads.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID

from app.db import get_conn
from app.schemas import TaskCreate, TaskUpdate
from app.services.entities import resolve_entity_name
from app.services.household import normalize_circle, shared_circles_for_sql


def _normalize_entities(entities: list[str] | None) -> list[str]:
    if not entities:
        return []
    seen: set[str] = set()
    out: list[str] = []
    for raw in entities:
        canonical = resolve_entity_name(raw)
        if canonical and canonical.lower() not in seen:
            seen.add(canonical.lower())
            out.append(canonical)
    return out


def _next_recurrence_due(base_dt: datetime, recurrence: str) -> datetime | None:
    rec = (recurrence or "").strip().lower().replace("_", " ").replace("-", " ")
    if not rec:
        return None
    if rec == "daily":
        return base_dt + timedelta(days=1)
    if rec == "weekly":
        return base_dt + timedelta(days=7)
    if rec in ("biweekly", "every 2 weeks"):
        return base_dt + timedelta(days=14)
    if rec == "monthly":
        return base_dt + timedelta(days=30)
    if rec == "quarterly":
        return base_dt + timedelta(days=90)
    if rec in ("yearly", "annual", "annually"):
        return base_dt + timedelta(days=365)

    m_days = re.search(r"(\d+)\s*(?:day|days|d)\b", rec)
    if m_days:
        return base_dt + timedelta(days=max(1, int(m_days.group(1))))
    m_weeks = re.search(r"(\d+)\s*(?:week|weeks|w)\b", rec)
    if m_weeks:
        return base_dt + timedelta(days=max(1, int(m_weeks.group(1))) * 7)
    m_months = re.search(r"(\d+)\s*(?:month|months|mo)\b", rec)
    if m_months:
        return base_dt + timedelta(days=max(1, int(m_months.group(1))) * 30)
    return None


def _unsnooze_due_tasks(conn: Any) -> None:
    conn.execute(
        """
        UPDATE tasks
        SET status = 'open', snoozed_until = NULL
        WHERE status = 'snoozed'
          AND snoozed_until IS NOT NULL
          AND snoozed_until <= now()
        """
    )


def list_tasks(
    *,
    current_user: str | None = None,
    user_circles: list[str] | None = None,
    status: str | None = None,
    assignee: str | None = None,
    scope: str | None = None,
    visibility: str | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    allowed_circles = shared_circles_for_sql(user_circles)
    with get_conn() as conn:
        _unsnooze_due_tasks(conn)
        conn.commit()

        clauses = [
            "(visibility = ANY(%s::text[]) OR (%s::text IS NOT NULL AND lower(owner_user) = lower(%s)))"
        ]
        params: list[Any] = [allowed_circles, current_user, current_user]

        if status and status != "all":
            if status == "active":
                clauses.append("status IN ('open', 'snoozed')")
            else:
                clauses.append("status = %s")
                params.append(status)

        if assignee:
            clauses.append("lower(assignee) = lower(%s)")
            params.append(assignee.strip())

        if visibility:
            clauses.append("visibility = %s")
            params.append(normalize_circle(visibility))

        if scope == "mine" and current_user:
            clauses.append("(lower(assignee) = lower(%s) OR lower(assignee) = 'household' OR lower(owner_user) = lower(%s))")
            params.extend([current_user, current_user])
        elif scope == "assigned_to_me" and current_user:
            clauses.append("lower(assignee) = lower(%s)")
            params.append(current_user)
        elif scope == "private" and current_user:
            clauses.append("visibility = 'private' AND lower(owner_user) = lower(%s)")
            params.append(current_user)
        elif scope and scope not in ("all", "mine", "assigned_to_me"):
            clauses.append("visibility = %s")
            params.append(normalize_circle(scope))

        where_sql = " AND ".join(clauses)
        params.append(limit)
        rows = conn.execute(
            f"""
            SELECT
                id, title, notes, checklist, status, priority,
                due_at, remind_at, snoozed_until, recurrence,
                assignee, visibility, owner_user, entities,
                source_document_id, source_thread_id,
                notified_at, completed_at, created_at, updated_at
            FROM tasks
            WHERE {where_sql}
            ORDER BY
                CASE status WHEN 'open' THEN 0 WHEN 'snoozed' THEN 1 ELSE 2 END,
                due_at ASC NULLS LAST,
                CASE priority WHEN 'high' THEN 0 WHEN 'normal' THEN 1 ELSE 2 END,
                created_at DESC
            LIMIT %s
            """,
            tuple(params),
        ).fetchall()

    return [dict(r) for r in rows]


def get_task_by_id(
    task_id: UUID | str,
    *,
    current_user: str | None = None,
    user_circles: list[str] | None = None,
) -> dict[str, Any] | None:
    allowed_circles = shared_circles_for_sql(user_circles)
    with get_conn() as conn:
        row = conn.execute(
            """
            SELECT
                id, title, notes, checklist, status, priority,
                due_at, remind_at, snoozed_until, recurrence,
                assignee, visibility, owner_user, entities,
                source_document_id, source_thread_id,
                notified_at, completed_at, created_at, updated_at
            FROM tasks
            WHERE id = %s::uuid
              AND (
                  visibility = ANY(%s::text[])
                  OR (%s::text IS NOT NULL AND lower(owner_user) = lower(%s))
              )
            """,
            (str(task_id), allowed_circles, current_user, current_user),
        ).fetchone()
    return dict(row) if row else None


def create_task(payload: TaskCreate, *, owner_user: str) -> dict[str, Any]:
    vis = normalize_circle(payload.visibility, "household")
    assignee = (payload.assignee or ("Household" if vis == "household" else owner_user)).strip() or owner_user
    checklist_data = [item.model_dump() for item in payload.checklist]
    entities = _normalize_entities(payload.entities)

    with get_conn() as conn:
        row = conn.execute(
            """
            INSERT INTO tasks (
                title, notes, checklist, status, priority,
                due_at, remind_at, recurrence, assignee,
                visibility, owner_user, entities,
                source_document_id, source_thread_id
            )
            VALUES (
                %s, %s, %s::jsonb, 'open', %s,
                %s, %s, %s, %s,
                %s, %s, %s,
                %s, %s
            )
            RETURNING
                id, title, notes, checklist, status, priority,
                due_at, remind_at, snoozed_until, recurrence,
                assignee, visibility, owner_user, entities,
                source_document_id, source_thread_id,
                notified_at, completed_at, created_at, updated_at
            """,
            (
                payload.title.strip(),
                (payload.notes or "").strip() or None,
                json.dumps(checklist_data),
                payload.priority,
                payload.due_at,
                payload.remind_at or payload.due_at,
                (payload.recurrence or "").strip() or None,
                assignee,
                vis,
                owner_user,
                entities,
                str(payload.source_document_id) if payload.source_document_id else None,
                str(payload.source_thread_id) if payload.source_thread_id else None,
            ),
        ).fetchone()
        conn.commit()
    return dict(row)


def update_task(
    task_id: UUID | str,
    payload: TaskUpdate,
    *,
    current_user: str | None = None,
    user_circles: list[str] | None = None,
) -> dict[str, Any] | None:
    existing = get_task_by_id(task_id, current_user=current_user, user_circles=user_circles)
    if not existing:
        return None

    updates = payload.model_dump(exclude_unset=True)
    title = updates["title"].strip() if updates.get("title") else existing["title"]
    notes = updates["notes"] if "notes" in updates else existing["notes"]
    checklist = (
        [item.model_dump() for item in payload.checklist]
        if payload.checklist is not None
        else existing["checklist"]
    )
    new_status = updates.get("status") or existing["status"]
    priority = updates.get("priority") or existing["priority"]
    if updates.get("clear_due_at"):
        due_at = None
    elif "due_at" in updates:
        due_at = updates["due_at"]
    else:
        due_at = existing["due_at"]

    remind_at = updates["remind_at"] if "remind_at" in updates else existing["remind_at"]
    snoozed_until = updates["snoozed_until"] if "snoozed_until" in updates else existing["snoozed_until"]
    recurrence = updates["recurrence"] if "recurrence" in updates else existing["recurrence"]
    assignee = (updates["assignee"].strip() if updates.get("assignee") else existing["assignee"]) or "Household"
    visibility = (
        normalize_circle(updates["visibility"])
        if updates.get("visibility")
        else existing["visibility"]
    )
    entities = (
        _normalize_entities(updates["entities"])
        if "entities" in updates and updates["entities"] is not None
        else existing["entities"]
    )

    now = datetime.now(timezone.utc)
    completed_at = existing["completed_at"]
    was_done = existing["status"] == "done"
    if new_status == "done" and not was_done:
        completed_at = now
        snoozed_until = None
    elif new_status == "open":
        completed_at = None
        snoozed_until = None
    elif new_status == "snoozed" and snoozed_until is None:
        snoozed_until = now + timedelta(days=1)

    with get_conn() as conn:
        row = conn.execute(
            """
            UPDATE tasks
            SET title = %s,
                notes = %s,
                checklist = %s::jsonb,
                status = %s,
                priority = %s,
                due_at = %s,
                remind_at = %s,
                snoozed_until = %s,
                recurrence = %s,
                assignee = %s,
                visibility = %s,
                entities = %s,
                completed_at = %s
            WHERE id = %s::uuid
            RETURNING
                id, title, notes, checklist, status, priority,
                due_at, remind_at, snoozed_until, recurrence,
                assignee, visibility, owner_user, entities,
                source_document_id, source_thread_id,
                notified_at, completed_at, created_at, updated_at
            """,
            (
                title,
                notes,
                json.dumps(checklist or []),
                new_status,
                priority,
                due_at,
                remind_at,
                snoozed_until,
                recurrence,
                assignee,
                visibility,
                entities,
                completed_at,
                str(task_id),
            ),
        ).fetchone()

        # If a recurring task was just completed, spawn the next occurrence cleanly
        if new_status == "done" and not was_done and recurrence:
            next_due = _next_recurrence_due(due_at or now, recurrence)
            if next_due:
                reset_checklist = [
                    {**item, "done": False}
                    for item in (checklist or [])
                    if isinstance(item, dict)
                ]
                conn.execute(
                    """
                    INSERT INTO tasks (
                        title, notes, checklist, status, priority,
                        due_at, remind_at, recurrence, assignee,
                        visibility, owner_user, entities,
                        source_document_id, source_thread_id
                    )
                    VALUES (
                        %s, %s, %s::jsonb, 'open', %s,
                        %s, %s, %s, %s,
                        %s, %s, %s,
                        %s, %s
                    )
                    """,
                    (
                        title,
                        notes,
                        json.dumps(reset_checklist),
                        priority,
                        next_due,
                        next_due,
                        recurrence,
                        assignee,
                        visibility,
                        existing["owner_user"],
                        entities,
                        str(existing["source_document_id"]) if existing.get("source_document_id") else None,
                        str(existing["source_thread_id"]) if existing.get("source_thread_id") else None,
                    ),
                )

        conn.commit()
    return dict(row) if row else None


def delete_task(
    task_id: UUID | str,
    *,
    current_user: str | None = None,
    user_circles: list[str] | None = None,
) -> bool:
    allowed_circles = shared_circles_for_sql(user_circles)
    with get_conn() as conn:
        row = conn.execute(
            """
            DELETE FROM tasks
            WHERE id = %s::uuid
              AND (
                  visibility = ANY(%s::text[])
                  OR (%s::text IS NOT NULL AND lower(owner_user) = lower(%s))
              )
            RETURNING id
            """,
            (str(task_id), allowed_circles, current_user, current_user),
        ).fetchone()
        conn.commit()
    return row is not None
