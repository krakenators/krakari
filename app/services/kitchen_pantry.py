"""Kitchen Pantry, Fridge, Freezer & Backstock Inventory CRUD."""

from __future__ import annotations

import logging
from datetime import date, timedelta
from typing import Any
from uuid import UUID

from app.db import get_conn
from app.schemas import PantryItemCreate, PantryItemUpdate
from app.services.household import normalize_circle, shared_circles_for_sql

logger = logging.getLogger(__name__)

# =============================================================================
# Pantry, Fridge & Backstock Inventory (`pantry_items`)
# =============================================================================
def list_pantry_items(
    *,
    current_user: str | None = None,
    user_circles: list[str] | None = None,
    location: str | None = None,
    status: str | None = None,
    search: str | None = None,
    expiring_within_days: int | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    allowed_circles = shared_circles_for_sql(user_circles)
    clauses = [
        "(visibility = ANY(%s::text[]) OR (%s::text IS NOT NULL AND lower(owner_user) = lower(%s)))"
    ]
    params: list[Any] = [allowed_circles, current_user, current_user]

    if location and location != "all":
        clauses.append("location = %s")
        params.append(location.strip().lower())
    if status and status != "all":
        clauses.append("status = %s")
        params.append(status.strip().lower())
    if search and search.strip():
        q = f"%{search.strip()}%"
        clauses.append("(name ILIKE %s OR COALESCE(notes, '') ILIKE %s OR COALESCE(source_store, '') ILIKE %s)")
        params.extend([q, q, q])
    if expiring_within_days is not None:
        cutoff = date.today() + timedelta(days=expiring_within_days)
        clauses.append("status <> 'out' AND expires_at IS NOT NULL AND expires_at <= %s")
        params.append(cutoff)

    params.append(limit)
    with get_conn() as conn:
        rows = conn.execute(
            f"""
            SELECT
                id, name, location, status, quantity_note, expires_at, purchased_at,
                source_store, notes, visibility, owner_user, updated_by, created_at, updated_at
            FROM pantry_items
            WHERE {' AND '.join(clauses)}
            ORDER BY
                CASE status WHEN 'low' THEN 0 WHEN 'in_stock' THEN 1 ELSE 2 END,
                expires_at ASC NULLS LAST,
                name ASC
            LIMIT %s
            """,
            tuple(params),
        ).fetchall()

    today = date.today()
    out: list[dict[str, Any]] = []
    for r in rows:
        item = dict(r)
        if item.get("expires_at"):
            item["days_until_expiry"] = (item["expires_at"] - today).days
        else:
            item["days_until_expiry"] = None
        out.append(item)
    return out


def upsert_pantry_item(
    payload: PantryItemCreate,
    *,
    current_user: str,
    user_circles: list[str] | None = None,
) -> dict[str, Any]:
    clean_name = payload.name.strip()
    vis = normalize_circle(payload.visibility, "household")
    allowed_circles = shared_circles_for_sql(user_circles)

    with get_conn() as conn:
        existing = conn.execute(
            """
            SELECT id, location, quantity_note, expires_at, purchased_at, source_store, notes, visibility
            FROM pantry_items
            WHERE lower(name) = lower(%s)
              AND (visibility = ANY(%s::text[]) OR lower(owner_user) = lower(%s))
            LIMIT 1
            """,
            (clean_name, allowed_circles, current_user),
        ).fetchone()

        if existing:
            # Update in-place when user updates status/expiry of an existing item
            row = conn.execute(
                """
                UPDATE pantry_items
                SET status = %s,
                    location = %s,
                    quantity_note = COALESCE(%s, quantity_note),
                    expires_at = COALESCE(%s, expires_at),
                    purchased_at = COALESCE(%s, purchased_at),
                    source_store = COALESCE(%s, source_store),
                    notes = COALESCE(%s, notes),
                    updated_by = %s
                WHERE id = %s::uuid
                RETURNING id, name, location, status, quantity_note, expires_at, purchased_at,
                          source_store, notes, visibility, owner_user, updated_by, created_at, updated_at
                """,
                (
                    payload.status,
                    payload.location or existing["location"],
                    (payload.quantity_note or "").strip() or None,
                    payload.expires_at,
                    payload.purchased_at,
                    (payload.source_store or "").strip() or None,
                    (payload.notes or "").strip() or None,
                    current_user,
                    str(existing["id"]),
                ),
            ).fetchone()
        else:
            row = conn.execute(
                """
                INSERT INTO pantry_items (
                    name, location, status, quantity_note, expires_at, purchased_at,
                    source_store, notes, visibility, owner_user, updated_by
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING id, name, location, status, quantity_note, expires_at, purchased_at,
                          source_store, notes, visibility, owner_user, updated_by, created_at, updated_at
                """,
                (
                    clean_name,
                    payload.location,
                    payload.status,
                    (payload.quantity_note or "").strip() or None,
                    payload.expires_at,
                    payload.purchased_at,
                    (payload.source_store or "").strip() or None,
                    (payload.notes or "").strip() or None,
                    vis,
                    current_user,
                    current_user,
                ),
            ).fetchone()
        conn.commit()

    item = dict(row)
    item["days_until_expiry"] = (item["expires_at"] - date.today()).days if item.get("expires_at") else None
    return item


def update_pantry_item(
    item_id: UUID | str,
    payload: PantryItemUpdate,
    *,
    current_user: str | None = None,
    user_circles: list[str] | None = None,
) -> dict[str, Any] | None:
    allowed_circles = shared_circles_for_sql(user_circles)
    with get_conn() as conn:
        existing = conn.execute(
            """
            SELECT id, name, location, status, quantity_note, expires_at, purchased_at,
                   source_store, notes, visibility, owner_user
            FROM pantry_items
            WHERE id = %s::uuid
              AND (visibility = ANY(%s::text[]) OR (%s::text IS NOT NULL AND lower(owner_user) = lower(%s)))
            """,
            (str(item_id), allowed_circles, current_user, current_user),
        ).fetchone()
        if not existing:
            return None

        updates = payload.model_dump(exclude_unset=True)
        name = updates["name"].strip() if updates.get("name") else existing["name"]
        location = updates.get("location") or existing["location"]
        status = updates.get("status") or existing["status"]
        quantity_note = updates["quantity_note"] if "quantity_note" in updates else existing["quantity_note"]
        if updates.get("clear_expires_at") or status == "out":
            expires_at = None if updates.get("clear_expires_at") else existing["expires_at"]
        elif "expires_at" in updates:
            expires_at = updates["expires_at"]
        else:
            expires_at = existing["expires_at"]
        purchased_at = updates["purchased_at"] if "purchased_at" in updates else existing["purchased_at"]
        source_store = updates["source_store"] if "source_store" in updates else existing["source_store"]
        notes = updates["notes"] if "notes" in updates else existing["notes"]
        visibility = normalize_circle(updates["visibility"]) if updates.get("visibility") else existing["visibility"]

        row = conn.execute(
            """
            UPDATE pantry_items
            SET name = %s,
                location = %s,
                status = %s,
                quantity_note = %s,
                expires_at = %s,
                purchased_at = %s,
                source_store = %s,
                notes = %s,
                visibility = %s,
                updated_by = COALESCE(%s, updated_by)
            WHERE id = %s::uuid
            RETURNING id, name, location, status, quantity_note, expires_at, purchased_at,
                      source_store, notes, visibility, owner_user, updated_by, created_at, updated_at
            """,
            (
                name,
                location,
                status,
                quantity_note,
                expires_at,
                purchased_at,
                source_store,
                notes,
                visibility,
                current_user,
                str(item_id),
            ),
        ).fetchone()
        conn.commit()

    item = dict(row)
    item["days_until_expiry"] = (item["expires_at"] - date.today()).days if item.get("expires_at") else None
    return item


def delete_pantry_item(
    item_id: UUID | str,
    *,
    current_user: str | None = None,
    user_circles: list[str] | None = None,
) -> bool:
    allowed_circles = shared_circles_for_sql(user_circles)
    with get_conn() as conn:
        row = conn.execute(
            """
            DELETE FROM pantry_items
            WHERE id = %s::uuid
              AND (visibility = ANY(%s::text[]) OR (%s::text IS NOT NULL AND lower(owner_user) = lower(%s)))
            RETURNING id
            """,
            (str(item_id), allowed_circles, current_user, current_user),
        ).fetchone()
        conn.commit()
    return row is not None


