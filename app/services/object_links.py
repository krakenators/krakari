"""Generalized Bi-Directional Internal Object Links & Context Dossier Aggregation.

Provides typed live links across Family Brain objects (`list_item`, `task`, `document`,
`event`, `entity`, `recipe`, `kitchen_deal`, `pantry_item`).

Key behaviors:
- Visibility-safe: Every resolved target enforces circle/owner visibility predicates so
  shared objects never leak private/restricted targets.
- Auto-expiring deal chips: `on_sale_via` links pointing to `kitchen_deals` whose
  `valid_until < CURRENT_DATE` are automatically omitted (unless `include_expired=True`),
  so expired sale tags cleanly fall off grocery lists the day after a sale ends.
"""

from __future__ import annotations

import json
import logging
from datetime import date
from typing import Any
from uuid import UUID

from app.db import get_conn
from app.services.entities import get_entity_by_id
from app.services.household import shared_circles_for_sql

logger = logging.getLogger(__name__)

VALID_OBJECT_TYPES = frozenset(
    {
        "list_item",
        "task",
        "document",
        "event",
        "entity",
        "recipe",
        "kitchen_deal",
        "pantry_item",
    }
)


def _format_deal_expiry(valid_until: date | None, ref: date) -> str | None:
    if not valid_until:
        return None
    days = (valid_until - ref).days
    if days < 0:
        return f"Expired {abs(days)}d ago"
    if days == 0:
        return "Ends today"
    if days == 1:
        return "Ends tomorrow"
    if days <= 6:
        return f"Ends {valid_until.strftime('%a')}"
    return f"Ends {valid_until.strftime('%b %d')}"


def _to_iso(val: Any) -> Any:
    if hasattr(val, "isoformat"):
        return val.isoformat()
    return val


def create_link(
    *,
    source_type: str,
    source_id: UUID | str,
    target_type: str,
    target_id: UUID | str,
    relation: str = "related_to",
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    st = source_type.strip().lower()
    tt = target_type.strip().lower()
    rel = (relation or "related_to").strip().lower()[:60]
    if st not in VALID_OBJECT_TYPES or tt not in VALID_OBJECT_TYPES:
        raise ValueError(f"Unsupported object type in link: {st} -> {tt}")

    meta_json = json.dumps(metadata or {})
    with get_conn() as conn:
        row = conn.execute(
            """
            INSERT INTO object_links (source_type, source_id, target_type, target_id, relation, metadata)
            VALUES (%s, %s::uuid, %s, %s::uuid, %s, %s::jsonb)
            ON CONFLICT (source_type, source_id, target_type, target_id, relation)
            DO UPDATE SET metadata = object_links.metadata || EXCLUDED.metadata
            RETURNING id, source_type, source_id, target_type, target_id, relation, metadata, created_at
            """,
            (st, str(source_id), tt, str(target_id), rel, meta_json),
        ).fetchone()
        conn.commit()
    out = dict(row)
    out["id"] = str(out["id"])
    out["source_id"] = str(out["source_id"])
    out["target_id"] = str(out["target_id"])
    out["created_at"] = _to_iso(out.get("created_at"))
    return out


def delete_link(link_id: UUID | str) -> bool:
    with get_conn() as conn:
        row = conn.execute(
            "DELETE FROM object_links WHERE id = %s::uuid RETURNING id",
            (str(link_id),),
        ).fetchone()
        conn.commit()
    return row is not None


def delete_links_for_object(object_type: str, object_id: UUID | str) -> int:
    ot = object_type.strip().lower()
    with get_conn() as conn:
        cur = conn.execute(
            """
            DELETE FROM object_links
            WHERE (source_type = %s AND source_id = %s::uuid)
               OR (target_type = %s AND target_id = %s::uuid)
            """,
            (ot, str(object_id), ot, str(object_id)),
        )
        deleted = cur.rowcount
        conn.commit()
    return int(deleted)


def _batch_resolve_targets(
    conn: Any,
    targets_by_type: dict[str, set[str]],
    *,
    allowed_circles: list[str],
    current_user: str | None,
    today: date,
) -> dict[tuple[str, str], dict[str, Any]]:
    resolved: dict[tuple[str, str], dict[str, Any]] = {}

    deal_ids = list(targets_by_type.get("kitchen_deal") or [])
    if deal_ids:
        rows = conn.execute(
            """
            SELECT id, store, item_name, category, sale_price, regular_price, unit,
                   notes, valid_from, valid_until, source_label
            FROM kitchen_deals
            WHERE id = ANY(%s::uuid[])
              AND (visibility = ANY(%s::text[]) OR (%s::text IS NOT NULL AND lower(COALESCE(owner_user, '')) = lower(%s)))
            """,
            (deal_ids, allowed_circles, current_user, current_user),
        ).fetchall()
        for r in rows:
            d = dict(r)
            vu = d.get("valid_until")
            is_expired = bool(isinstance(vu, date) and vu < today)
            days_left = (vu - today).days if isinstance(vu, date) else None
            price_part = f" · {d['sale_price']}" if d.get("sale_price") else ""
            resolved[("kitchen_deal", str(d["id"]))] = {
                "target_type": "kitchen_deal",
                "target_id": str(d["id"]),
                "label": f"{d['store']}{price_part}",
                "sublabel": _format_deal_expiry(vu, today),
                "is_expired": is_expired,
                "href": "/kitchen?tab=deals",
                "preview": {
                    "id": str(d["id"]),
                    "store": d["store"],
                    "item_name": d["item_name"],
                    "category": d.get("category"),
                    "sale_price": d.get("sale_price"),
                    "regular_price": d.get("regular_price"),
                    "unit": d.get("unit"),
                    "notes": d.get("notes"),
                    "valid_from": _to_iso(d.get("valid_from")),
                    "valid_until": _to_iso(vu),
                    "days_left": days_left,
                    "is_expired": is_expired,
                },
            }

    doc_ids = list((targets_by_type.get("document") or set()) | (targets_by_type.get("recipe") or set()))
    if doc_ids:
        rows = conn.execute(
            """
            SELECT id, title, summary, domain, category, doc_date, metadata
            FROM documents
            WHERE id = ANY(%s::uuid[])
              AND (visibility = ANY(%s::text[]) OR (%s::text IS NOT NULL AND lower(COALESCE(owner_user, '')) = lower(%s)))
            """,
            (doc_ids, allowed_circles, current_user, current_user),
        ).fetchall()
        for r in rows:
            d = dict(r)
            doc_id = str(d["id"])
            is_recipe = d.get("domain") == "kitchen"
            meta = d.get("metadata") if isinstance(d.get("metadata"), dict) else {}
            source_url = meta.get("source_url") or meta.get("url")
            original_filename = meta.get("filename") or meta.get("original_filename")
            entry = {
                "target_type": "recipe" if is_recipe else "document",
                "target_id": doc_id,
                "label": d.get("title") or original_filename or "Record",
                "sublabel": "Recipe" if is_recipe else (d.get("category") or "Document"),
                "is_expired": False,
                "href": f"/kitchen?tab=recipes&recipe={doc_id}" if is_recipe else f"/vault?tab=library&doc={doc_id}",
                "preview": {
                    "id": doc_id,
                    "title": d.get("title"),
                    "summary": d.get("summary"),
                    "domain": d.get("domain"),
                    "category": d.get("category"),
                    "doc_date": _to_iso(d.get("doc_date")),
                    "original_filename": original_filename,
                    "source_url": source_url,
                },
            }
            resolved[("document", doc_id)] = entry
            resolved[("recipe", doc_id)] = entry

    entity_ids = list(targets_by_type.get("entity") or [])
    if entity_ids:
        rows = conn.execute(
            """
            SELECT id, entity_type, canonical_name, description, attributes, is_core
            FROM entities
            WHERE id = ANY(%s::uuid[])
            """,
            (entity_ids,),
        ).fetchall()
        for r in rows:
            e = dict(r)
            eid = str(e["id"])
            resolved[("entity", eid)] = {
                "target_type": "entity",
                "target_id": eid,
                "label": e["canonical_name"],
                "sublabel": e["entity_type"],
                "is_expired": False,
                "href": f"/vault/entity/{eid}",
                "preview": {
                    "id": eid,
                    "entity_type": e["entity_type"],
                    "canonical_name": e["canonical_name"],
                    "description": e.get("description"),
                    "attributes": e.get("attributes") or {},
                    "is_core": bool(e.get("is_core")),
                },
            }

    task_ids = list(targets_by_type.get("task") or [])
    if task_ids:
        rows = conn.execute(
            """
            SELECT id, title, status, priority, due_at, assignee, notes
            FROM tasks
            WHERE id = ANY(%s::uuid[])
              AND (visibility = ANY(%s::text[]) OR (%s::text IS NOT NULL AND lower(COALESCE(owner_user, '')) = lower(%s)))
            """,
            (task_ids, allowed_circles, current_user, current_user),
        ).fetchall()
        for r in rows:
            t = dict(r)
            tid = str(t["id"])
            resolved[("task", tid)] = {
                "target_type": "task",
                "target_id": tid,
                "label": t["title"],
                "sublabel": t.get("status"),
                "is_expired": False,
                "href": "/tasks",
                "preview": {
                    "id": tid,
                    "title": t["title"],
                    "status": t.get("status"),
                    "priority": t.get("priority"),
                    "due_at": _to_iso(t.get("due_at")),
                    "assignee": t.get("assignee"),
                    "notes": t.get("notes"),
                },
            }

    list_item_ids = list(targets_by_type.get("list_item") or [])
    if list_item_ids:
        rows = conn.execute(
            """
            SELECT i.id, i.list_id, i.name, i.quantity, i.section, i.checked, i.notes, l.name AS list_name
            FROM list_items i
            JOIN lists l ON l.id = i.list_id
            WHERE i.id = ANY(%s::uuid[])
              AND (l.visibility = ANY(%s::text[]) OR (%s::text IS NOT NULL AND lower(l.owner_user) = lower(%s)))
            """,
            (list_item_ids, allowed_circles, current_user, current_user),
        ).fetchall()
        for r in rows:
            it = dict(r)
            iid = str(it["id"])
            resolved[("list_item", iid)] = {
                "target_type": "list_item",
                "target_id": iid,
                "label": it["name"],
                "sublabel": it.get("list_name") or "List",
                "is_expired": False,
                "href": "/tasks?tab=lists",
                "preview": {
                    "id": iid,
                    "list_id": str(it["list_id"]),
                    "list_name": it.get("list_name"),
                    "name": it["name"],
                    "quantity": it.get("quantity"),
                    "section": it.get("section"),
                    "checked": bool(it.get("checked")),
                    "notes": it.get("notes"),
                },
            }

    return resolved


def resolve_links_for_sources(
    source_type: str,
    source_ids: list[str | UUID],
    *,
    current_user: str | None = None,
    user_circles: list[str] | None = None,
    include_expired: bool = False,
) -> dict[str, list[dict[str, Any]]]:
    """Batch-resolve active outgoing object links for a list of source IDs."""
    str_ids = [str(sid) for sid in source_ids if sid]
    if not str_ids:
        return {}

    allowed_circles = shared_circles_for_sql(user_circles)
    today = date.today()
    out: dict[str, list[dict[str, Any]]] = {sid: [] for sid in str_ids}

    with get_conn() as conn:
        raw_links = conn.execute(
            """
            SELECT id, source_type, source_id, target_type, target_id, relation, metadata, created_at
            FROM object_links
            WHERE source_type = %s
              AND source_id = ANY(%s::uuid[])
            ORDER BY created_at ASC
            """,
            (source_type.strip().lower(), str_ids),
        ).fetchall()
        if not raw_links:
            return out

        targets_by_type: dict[str, set[str]] = {}
        for lnk in raw_links:
            tt = str(lnk["target_type"])
            targets_by_type.setdefault(tt, set()).add(str(lnk["target_id"]))

        resolved_targets = _batch_resolve_targets(
            conn,
            targets_by_type,
            allowed_circles=allowed_circles,
            current_user=current_user,
            today=today,
        )

    for lnk in raw_links:
        sid = str(lnk["source_id"])
        tt = str(lnk["target_type"])
        tid = str(lnk["target_id"])
        rel = str(lnk["relation"])
        target = resolved_targets.get((tt, tid))
        if not target:
            continue
        # Automatically drop expired deal chips on shopping lists unless explicitly requested!
        if not include_expired and rel == "on_sale_via" and target.get("is_expired"):
            continue
        out.setdefault(sid, []).append(
            {
                "id": str(lnk["id"]),
                "relation": rel,
                "direction": "outgoing",
                "metadata": lnk.get("metadata") or {},
                **target,
            }
        )
    return out


def get_links_for_object(
    object_type: str,
    object_id: UUID | str,
    *,
    current_user: str | None = None,
    user_circles: list[str] | None = None,
    include_expired: bool = False,
) -> list[dict[str, Any]]:
    """Return both outgoing and incoming resolved links for a single object."""
    ot = object_type.strip().lower()
    oid = str(object_id)
    allowed_circles = shared_circles_for_sql(user_circles)
    today = date.today()

    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT id, source_type, source_id, target_type, target_id, relation, metadata, created_at
            FROM object_links
            WHERE (source_type = %s AND source_id = %s::uuid)
               OR (target_type = %s AND target_id = %s::uuid)
            ORDER BY created_at ASC
            """,
            (ot, oid, ot, oid),
        ).fetchall()
        if not rows:
            return []

        targets_by_type: dict[str, set[str]] = {}
        for r in rows:
            if str(r["source_type"]) == ot and str(r["source_id"]) == oid:
                targets_by_type.setdefault(str(r["target_type"]), set()).add(str(r["target_id"]))
            else:
                targets_by_type.setdefault(str(r["source_type"]), set()).add(str(r["source_id"]))

        resolved_targets = _batch_resolve_targets(
            conn,
            targets_by_type,
            allowed_circles=allowed_circles,
            current_user=current_user,
            today=today,
        )

    results: list[dict[str, Any]] = []
    for r in rows:
        is_outgoing = str(r["source_type"]) == ot and str(r["source_id"]) == oid
        peer_type = str(r["target_type"]) if is_outgoing else str(r["source_type"])
        peer_id = str(r["target_id"]) if is_outgoing else str(r["source_id"])
        rel = str(r["relation"])
        target = resolved_targets.get((peer_type, peer_id))
        if not target:
            continue
        if not include_expired and rel == "on_sale_via" and target.get("is_expired"):
            continue
        results.append(
            {
                "id": str(r["id"]),
                "relation": rel,
                "direction": "outgoing" if is_outgoing else "incoming",
                "metadata": r.get("metadata") or {},
                **target,
            }
        )
    return results


def get_entity_dossier(
    entity_id: UUID | str,
    *,
    current_user: str | None = None,
    user_circles: list[str] | None = None,
) -> dict[str, Any] | None:
    """Assemble the full Context Dossier for an entity (facts, tasks, list items, timeline, docs)."""
    ent = get_entity_by_id(entity_id)
    if not ent:
        return None

    canonical = str(ent["canonical_name"])
    aliases = [str(a) for a in (ent.get("aliases") or []) if a]
    match_names = [canonical, *aliases]
    allowed_circles = shared_circles_for_sql(user_circles)

    with get_conn() as conn:
        # 1. Open tasks mentioning this entity OR explicitly linked via object_links
        task_rows = conn.execute(
            """
            SELECT DISTINCT t.id, t.title, t.notes, t.checklist, t.status, t.priority,
                   t.due_at, t.remind_at, t.snoozed_until, t.recurrence, t.assignee,
                   t.visibility, t.owner_user, t.entities, t.source_document_id,
                   t.created_at, t.updated_at
            FROM tasks t
            LEFT JOIN object_links ol
              ON ol.source_type = 'task'
             AND ol.source_id = t.id
             AND ol.target_type = 'entity'
             AND ol.target_id = %s::uuid
            WHERE (t.visibility = ANY(%s::text[]) OR (%s::text IS NOT NULL AND lower(t.owner_user) = lower(%s)))
              AND t.status IN ('open', 'snoozed')
              AND (
                  ol.id IS NOT NULL
                  OR EXISTS (
                      SELECT 1 FROM unnest(t.entities) AS te
                      WHERE lower(te) = ANY(%s::text[])
                  )
                  OR t.title ILIKE %s
              )
            ORDER BY t.due_at ASC NULLS LAST, t.created_at DESC
            LIMIT 15
            """,
            (
                str(entity_id),
                allowed_circles,
                current_user,
                current_user,
                [m.lower() for m in match_names],
                f"%{canonical}%",
            ),
        ).fetchall()

        # 2. Unchecked list items linked via object_links OR mentioning the entity in notes/name
        list_item_rows = conn.execute(
            """
            SELECT DISTINCT i.id, i.list_id, i.name, i.quantity, i.section, i.checked,
                   i.notes, i.added_by, i.created_at, l.name AS list_name
            FROM list_items i
            JOIN lists l ON l.id = i.list_id
            LEFT JOIN object_links ol
              ON ol.source_type = 'list_item'
             AND ol.source_id = i.id
             AND ol.target_type = 'entity'
             AND ol.target_id = %s::uuid
            WHERE i.checked = false
              AND (l.visibility = ANY(%s::text[]) OR (%s::text IS NOT NULL AND lower(l.owner_user) = lower(%s)))
              AND (
                  ol.id IS NOT NULL
                  OR COALESCE(i.notes, '') ILIKE %s
                  OR i.name ILIKE %s
              )
            ORDER BY i.created_at DESC
            LIMIT 15
            """,
            (
                str(entity_id),
                allowed_circles,
                current_user,
                current_user,
                f"%{canonical}%",
                f"%{canonical}%",
            ),
        ).fetchall()

        # 3. Documents mentioning this entity OR explicitly linked via object_links
        doc_rows = conn.execute(
            """
            SELECT d.id, d.title, d.summary, d.doc_date, d.category, d.domain,
                   d.source_type, d.mime_type, d.entities, d.people, d.tags,
                   d.visibility, d.owner_user, d.status, d.ingested_at, d.metadata
            FROM documents d
            WHERE d.domain != 'smart_capture'
              AND (d.visibility = ANY(%s::text[]) OR (%s::text IS NOT NULL AND lower(COALESCE(d.owner_user, '')) = lower(%s)))
              AND (
                  EXISTS (
                      SELECT 1 FROM object_links ol
                      WHERE ol.source_type IN ('document', 'recipe')
                        AND ol.source_id = d.id
                        AND ol.target_type = 'entity'
                        AND ol.target_id = %s::uuid
                  )
                  OR EXISTS (
                      SELECT 1 FROM unnest(d.entities) AS de
                      WHERE lower(de) = ANY(%s::text[])
                  )
                  OR EXISTS (
                      SELECT 1 FROM unnest(d.people) AS dp
                      WHERE lower(dp) = ANY(%s::text[])
                  )
              )
            ORDER BY COALESCE(d.doc_date, d.ingested_at) DESC
            LIMIT 25
            """,
            (
                allowed_circles,
                current_user,
                current_user,
                str(entity_id),
                [m.lower() for m in match_names],
                [m.lower() for m in match_names],
            ),
        ).fetchall()

        # 4. Chronological timeline events mentioning this entity (fast visibility-aware SQL)
        event_rows = conn.execute(
            """
            SELECT e.id, e.document_id, e.event_date, e.date_precision, e.people, e.entities,
                   e.category, e.title, e.provider_or_location, e.details,
                   d.title AS document_title
            FROM events e
            LEFT JOIN documents d ON d.id = e.document_id
            WHERE (d.id IS NULL OR COALESCE(d.domain, 'household') != 'smart_capture')
              AND (
                  d.id IS NULL
                  OR d.visibility = ANY(%s::text[])
                  OR (%s::text IS NOT NULL AND lower(COALESCE(d.owner_user, d.ingested_by, '')) = lower(%s))
              )
              AND (
                  EXISTS (SELECT 1 FROM unnest(e.entities) AS ee WHERE lower(ee) = ANY(%s::text[]))
                  OR EXISTS (SELECT 1 FROM unnest(e.people) AS ep WHERE lower(ep) = ANY(%s::text[]))
              )
            ORDER BY e.event_date DESC, e.created_at DESC
            LIMIT 25
            """,
            (
                allowed_circles,
                current_user,
                current_user,
                [m.lower() for m in match_names],
                [m.lower() for m in match_names],
            ),
        ).fetchall()

    tasks = []
    for r in task_rows:
        t = dict(r)
        t["id"] = str(t["id"])
        if t.get("source_document_id"):
            t["source_document_id"] = str(t["source_document_id"])
        for ts in ("due_at", "remind_at", "snoozed_until", "created_at", "updated_at"):
            t[ts] = _to_iso(t.get(ts))
        tasks.append(t)

    list_items = []
    for r in list_item_rows:
        it = dict(r)
        it["id"] = str(it["id"])
        it["list_id"] = str(it["list_id"])
        it["created_at"] = _to_iso(it.get("created_at"))
        list_items.append(it)

    documents = []
    for r in doc_rows:
        d = dict(r)
        d["id"] = str(d["id"])
        d["doc_date"] = _to_iso(d.get("doc_date"))
        d["ingested_at"] = _to_iso(d.get("ingested_at"))
        meta = d.pop("metadata", None)
        if isinstance(meta, dict):
            d["original_filename"] = meta.get("filename") or meta.get("original_filename")
        documents.append(d)

    events = []
    for r in event_rows:
        ev = dict(r)
        ev["id"] = str(ev["id"])
        if ev.get("document_id"):
            ev["document_id"] = str(ev["document_id"])
        ev["event_date"] = _to_iso(ev.get("event_date"))
        events.append(ev)

    return {
        "entity": ent,
        "tasks": tasks,
        "list_items": list_items,
        "events": events,
        "documents": documents,
    }
