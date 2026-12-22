"""Tests for Phase 4C generalized object_links, auto-expiring deal chips, and meal plan web provenance."""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch
from uuid import uuid4

from fastapi.testclient import TestClient

from app.main import app
from app.services import kitchen_deals, object_links


class _FakeCursor:
    def __init__(self, rows):
        self._rows = rows

    def fetchall(self):
        return self._rows

    def fetchone(self):
        return self._rows[0] if self._rows else None


def test_resolve_links_auto_hides_expired_deal_chips():
    item_id = str(uuid4())
    active_deal_id = str(uuid4())
    expired_deal_id = str(uuid4())
    today = date.today()

    raw_links = [
        {
            "id": str(uuid4()),
            "source_type": "list_item",
            "source_id": item_id,
            "target_type": "kitchen_deal",
            "target_id": active_deal_id,
            "relation": "on_sale_via",
            "metadata": {},
            "created_at": today,
        },
        {
            "id": str(uuid4()),
            "source_type": "list_item",
            "source_id": item_id,
            "target_type": "kitchen_deal",
            "target_id": expired_deal_id,
            "relation": "on_sale_via",
            "metadata": {},
            "created_at": today,
        },
    ]

    deal_rows = [
        {
            "id": active_deal_id,
            "store": "Lidl",
            "item_name": "Chicken Thighs",
            "category": "meat",
            "sale_price": "$1.99/lb",
            "regular_price": "$3.49/lb",
            "unit": "per lb",
            "notes": None,
            "valid_from": today - timedelta(days=1),
            "valid_until": today + timedelta(days=2),
            "source_label": "Lidl Circular",
        },
        {
            "id": expired_deal_id,
            "store": "Local Market",
            "item_name": "Chicken Thighs",
            "category": "meat",
            "sale_price": "$2.49/lb",
            "regular_price": None,
            "unit": "per lb",
            "notes": None,
            "valid_from": today - timedelta(days=7),
            "valid_until": today - timedelta(days=1),
            "source_label": "Old Circular",
        },
    ]

    def _fake_execute(sql, params=None):
        if "FROM object_links" in sql:
            return _FakeCursor(raw_links)
        if "FROM kitchen_deals" in sql:
            return _FakeCursor(deal_rows)
        return _FakeCursor([])

    fake_conn = MagicMock()
    fake_conn.execute.side_effect = _fake_execute
    fake_cm = MagicMock()
    fake_cm.__enter__.return_value = fake_conn

    with patch.object(object_links, "get_conn", return_value=fake_cm):
        active_only = object_links.resolve_links_for_sources(
            "list_item",
            [item_id],
            current_user="Alex",
            user_circles=["household"],
            include_expired=False,
        )
        with_expired = object_links.resolve_links_for_sources(
            "list_item",
            [item_id],
            current_user="Alex",
            user_circles=["household"],
            include_expired=True,
        )

    assert len(active_only[item_id]) == 1
    assert active_only[item_id][0]["target_id"] == active_deal_id
    assert active_only[item_id][0]["label"] == "Lidl · $1.99/lb"
    assert len(with_expired[item_id]) == 2


def test_meal_plan_enriches_deal_links_and_web_urls():
    deal_id = str(uuid4())
    fake_deals = [
        {
            "id": deal_id,
            "store": "Lidl",
            "item_name": "Boneless Chicken Thighs",
            "sale_price": "$1.99/lb",
            "unit": "per lb",
            "valid_until": (date.today() + timedelta(days=3)).isoformat(),
        }
    ]
    fake_web = {
        "used": True,
        "summary": "Lemon Garlic Chicken Thighs from Budget Bytes",
        "candidates": [
            {
                "title": "Lemon Garlic Chicken Thighs - Budget Bytes",
                "url": "https://www.budgetbytes.com/lemon-garlic-chicken-thighs/",
                "domain": "budgetbytes.com",
            }
        ],
    }
    fake_llm_plan = {
        "summary": "Great weeknight plan.",
        "meals": [
            {
                "title": "Lemon Garlic Chicken Thighs",
                "description": "Crispy skillet chicken.",
                "prep_time": "30 min",
                "uses_deals": ["Chicken Thighs ($1.99/lb at Lidl)"],
                "uses_pantry": [],
                "saved_recipe_id": None,
                "saved_recipe_title": None,
                "recipe_url": None,
                "recipe_source": "Budget Bytes",
                "missing_ingredients": [
                    {"name": "Boneless Chicken Thighs", "quantity": "2 lbs", "section": "Meat & Seafood"},
                    {"name": "Fresh Lemon", "quantity": "2", "section": "Produce"},
                ],
            }
        ],
    }

    fake_router = MagicMock()
    fake_router.extract_json.return_value = fake_llm_plan

    with (
        patch.object(kitchen_deals, "get_llm_router", return_value=fake_router),
        patch.object(kitchen_deals, "list_deals", return_value=fake_deals),
        patch.object(kitchen_deals, "list_pantry_items", return_value=[]),
        patch.object(kitchen_deals, "list_recipes", return_value=[]),
        patch.object(kitchen_deals, "_search_web_recipes", return_value=fake_web),
    ):
        result = kitchen_deals.generate_deal_meal_plan(num_meals=1, current_user="Alex")

    assert len(result["meals"]) == 1
    meal = result["meals"][0]
    # Verified web recipe URL was automatically backfilled from Gemini Search Grounding
    assert meal["recipe_url"] == "https://www.budgetbytes.com/lemon-garlic-chicken-thighs/"
    # Missing chicken ingredient was automatically matched & linked to the Lidl deal_id
    chicken = meal["missing_ingredients"][0]
    assert chicken["deal_id"] == deal_id
    assert chicken["deal_store"] == "Lidl"
    assert chicken["deal_price"] == "$1.99/lb"
    # Non-deal ingredient stays unlinked
    assert meal["missing_ingredients"][1]["deal_id"] is None


def test_links_and_dossier_endpoints_registered():
    client = TestClient(app)
    eid = str(uuid4())
    fake_dossier = {
        "entity": {
            "id": eid,
            "entity_type": "pet",
            "canonical_name": "Buddy",
            "aliases": [],
            "description": "Labrador Retriever",
            "attributes": {"weight": "67.4 lbs"},
            "is_core": True,
        },
        "tasks": [],
        "list_items": [],
        "events": [],
        "documents": [],
    }
    with patch("app.routers.entities.get_entity_dossier", return_value=fake_dossier):
        resp = client.get(f"/api/entities/{eid}/dossier")
    assert resp.status_code == 200
    assert resp.json()["entity"]["canonical_name"] == "Buddy"


def test_get_entity_dossier_queries_valid_document_columns():
    eid = str(uuid4())
    doc_id = str(uuid4())
    executed_sqls: list[str] = []

    class _FakeCursor:
        def __init__(self, rows):
            self._rows = rows

        def fetchall(self):
            return self._rows

    class _FakeConn:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, sql, params=None):
            executed_sqls.append(sql)
            if "FROM events" in sql:
                return _FakeCursor(
                    [
                        {
                            "id": str(uuid4()),
                            "document_id": doc_id,
                            "event_date": date.today(),
                            "date_precision": "day",
                            "people": ["Alex"],
                            "entities": ["Alex"],
                            "category": "health",
                            "title": "Annual Physical",
                            "provider_or_location": "Primary Care",
                            "details": "All clear",
                            "document_title": "Physical Exam",
                        }
                    ]
                )
            if "FROM documents" in sql:
                return _FakeCursor(
                    [
                        {
                            "id": doc_id,
                            "title": "Physical Exam",
                            "summary": "Annual checkup",
                            "doc_date": None,
                            "category": "health",
                            "domain": "household",
                            "source_type": "pdf",
                            "mime_type": "application/pdf",
                            "entities": ["Alex"],
                            "people": ["Alex"],
                            "tags": [],
                            "visibility": "household",
                            "owner_user": "Alex",
                            "status": "processed",
                            "ingested_at": None,
                            "metadata": {"filename": "exam.pdf"},
                        }
                    ]
                )
            return _FakeCursor([])

    fake_entity = {
        "id": eid,
        "entity_type": "person",
        "canonical_name": "Alex",
        "aliases": [],
        "description": "",
        "attributes": {},
        "is_core": True,
    }
    with (
        patch.object(object_links, "get_entity_by_id", return_value=fake_entity),
        patch.object(object_links, "get_conn", return_value=_FakeConn()),
    ):
        dossier = object_links.get_entity_dossier(eid, current_user="Alex", user_circles=["household"])

    assert dossier is not None
    assert len(dossier["documents"]) == 1
    assert dossier["documents"][0]["original_filename"] == "exam.pdf"
    assert len(dossier["events"]) == 1
    assert dossier["events"][0]["title"] == "Annual Physical"
    doc_sql = next(s for s in executed_sqls if "FROM documents" in s)
    for bad_col in ("d.original_filename", "d.ingest_status", "d.created_at"):
        assert bad_col not in doc_sql
    assert "d.ingested_at" in doc_sql
    assert "d.status" in doc_sql


def _load_migration_table_columns() -> dict[str, set[str]]:
    """Parse CREATE TABLE and ALTER TABLE ADD COLUMN statements from migrations/*.sql."""
    root = Path(__file__).resolve().parents[1]
    tables: dict[str, set[str]] = {}
    sql_keywords = {
        "PRIMARY",
        "UNIQUE",
        "FOREIGN",
        "CHECK",
        "CONSTRAINT",
        "CREATE",
        "INDEX",
        "ON",
        "DEFAULT",
    }

    for sql_file in sorted((root / "migrations").glob("*.sql")):
        text = sql_file.read_text(encoding="utf-8")
        # Strip single-line comments
        cleaned = re.sub(r"--[^\n]*", "", text)

        for match in re.finditer(
            r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?([a-z_][a-z0-9_]*)\s*\((.*?)\);",
            cleaned,
            flags=re.IGNORECASE | re.DOTALL,
        ):
            tbl = match.group(1).lower()
            body = match.group(2)
            cols = tables.setdefault(tbl, set())
            for line in body.splitlines():
                m_col = re.match(r"^\s*([a-z_][a-z0-9_]*)\s+[A-Z]", line.strip(), flags=re.IGNORECASE)
                if m_col and m_col.group(1).upper() not in sql_keywords:
                    cols.add(m_col.group(1).lower())

        for match in re.finditer(
            r"ALTER\s+TABLE\s+(?:IF\s+EXISTS\s+)?([a-z_][a-z0-9_]*)\s+(.*?);",
            cleaned,
            flags=re.IGNORECASE | re.DOTALL,
        ):
            tbl = match.group(1).lower()
            alter_body = match.group(2)
            cols = tables.setdefault(tbl, set())
            for col_m in re.finditer(
                r"ADD\s+COLUMN\s+(?:IF\s+NOT\s+EXISTS\s+)?([a-z_][a-z0-9_]*)\b",
                alter_body,
                flags=re.IGNORECASE,
            ):
                cols.add(col_m.group(1).lower())

    return tables


def _assert_sql_columns_exist(sql: str, schema: dict[str, set[str]]) -> None:
    """Verify every qualified alias.column in SQL exists in the corresponding migration table."""
    alias_to_table: dict[str, str] = {}
    for m in re.finditer(
        r"\b(?:FROM|JOIN)\s+([a-z_][a-z0-9_]*)(?:\s+(?:AS\s+)?([a-z_][a-z0-9_]*))?\b",
        sql,
        flags=re.IGNORECASE,
    ):
        tbl = m.group(1).lower()
        if tbl not in schema:
            continue
        alias = (m.group(2) or tbl).lower()
        if alias.upper() in {"WHERE", "ON", "LEFT", "RIGHT", "INNER", "JOIN", "ORDER", "LIMIT", "GROUP", "SET"}:
            alias = tbl
        alias_to_table[alias] = tbl

    for alias, col in re.findall(r"\b([a-z_][a-z0-9_]*)\.([a-z_][a-z0-9_]*)\b", sql, flags=re.IGNORECASE):
        a_low = alias.lower()
        c_low = col.lower()
        if a_low in alias_to_table:
            tbl = alias_to_table[a_low]
            assert c_low in schema[tbl], (
                f"SQL references nonexistent column `{a_low}.{c_low}` on table `{tbl}`. "
                f"Valid columns: {sorted(schema[tbl])}"
            )

    # Also validate unqualified SELECT columns when querying a single known table without alias
    if len(alias_to_table) == 1:
        tbl = next(iter(alias_to_table.values()))
        sel_m = re.search(r"SELECT\s+(?:DISTINCT\s+)?(.*?)\s+FROM\s+", sql, flags=re.IGNORECASE | re.DOTALL)
        if sel_m:
            for item in sel_m.group(1).split(","):
                tok = item.strip()
                if re.fullmatch(r"[a-z_][a-z0-9_]*", tok, flags=re.IGNORECASE):
                    assert tok.lower() in schema[tbl], (
                        f"SQL selects nonexistent column `{tok}` on table `{tbl}`. "
                        f"Valid columns: {sorted(schema[tbl])}"
                    )


def test_dossier_and_link_sql_columns_match_migrations():
    schema = _load_migration_table_columns()
    for required_table in ("documents", "tasks", "lists", "list_items", "events", "entities", "kitchen_deals", "object_links"):
        assert required_table in schema, f"Failed to parse table `{required_table}` from migrations"

    executed_sqls: list[str] = []

    class _RecordingConn:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, sql, params=None):
            executed_sqls.append(sql)
            return _FakeCursor([])

    eid = str(uuid4())
    fake_entity = {
        "id": eid,
        "entity_type": "person",
        "canonical_name": "Sam",
        "aliases": ["A"],
        "description": "",
        "attributes": {},
        "is_core": True,
    }
    conn = _RecordingConn()
    with (
        patch.object(object_links, "get_entity_by_id", return_value=fake_entity),
        patch.object(object_links, "get_conn", return_value=conn),
    ):
        object_links.get_entity_dossier(eid, current_user="Alex", user_circles=["household"])

    object_links._batch_resolve_targets(
        conn,
        {
            "kitchen_deal": {str(uuid4())},
            "document": {str(uuid4())},
            "entity": {str(uuid4())},
            "task": {str(uuid4())},
            "list_item": {str(uuid4())},
        },
        allowed_circles=["household"],
        current_user="Alex",
        today=date.today(),
    )

    assert len(executed_sqls) >= 9
    for sql in executed_sqls:
        _assert_sql_columns_exist(sql, schema)


def test_dossier_endpoint_end_to_end_real_service():
    client = TestClient(app)
    eid = uuid4()
    task_id = uuid4()
    item_id = uuid4()
    list_id = uuid4()
    doc_id = uuid4()
    ev_id = uuid4()
    now = datetime.now(timezone.utc)
    captured_params: list[tuple] = []

    class _FullDossierConn:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, sql, params=None):
            if params:
                captured_params.append(params)
            if "FROM tasks" in sql:
                return _FakeCursor(
                    [
                        {
                            "id": task_id,
                            "title": "Renew Sam passport",
                            "notes": "Check expiry",
                            "checklist": [],
                            "status": "open",
                            "priority": "high",
                            "due_at": now,
                            "remind_at": None,
                            "snoozed_until": None,
                            "recurrence": None,
                            "assignee": "Sam",
                            "visibility": "household",
                            "owner_user": "Alex",
                            "entities": ["Sam"],
                            "source_document_id": doc_id,
                            "created_at": now,
                            "updated_at": now,
                        }
                    ]
                )
            if "FROM list_items" in sql:
                return _FakeCursor(
                    [
                        {
                            "id": item_id,
                            "list_id": list_id,
                            "name": "Passport photos",
                            "quantity": "2",
                            "section": "Errands",
                            "checked": False,
                            "notes": "For Sam",
                            "added_by": "Alex",
                            "created_at": now,
                            "list_name": "Errands",
                        }
                    ]
                )
            if "FROM documents" in sql:
                return _FakeCursor(
                    [
                        {
                            "id": doc_id,
                            "title": "Passport Scan",
                            "summary": "Passport copy",
                            "doc_date": None,
                            "category": "identity",
                            "domain": "household",
                            "source_type": "pdf",
                            "mime_type": "application/pdf",
                            "entities": [],
                            "people": ["Sam"],
                            "tags": ["passport"],
                            "visibility": "household",
                            "owner_user": "Alex",
                            "status": "processed",
                            "ingested_at": now,
                            "metadata": {"original_filename": "sam-passport.pdf"},
                        }
                    ]
                )
            if "FROM events" in sql:
                return _FakeCursor(
                    [
                        {
                            "id": ev_id,
                            "document_id": doc_id,
                            "event_date": date(2026, 6, 15),
                            "date_precision": "day",
                            "people": ["Sam"],
                            "entities": [],
                            "category": "identity",
                            "title": "Passport Issued",
                            "provider_or_location": "US Dept of State",
                            "details": None,
                            "document_title": "Passport Scan",
                        }
                    ]
                )
            return _FakeCursor([])

    fake_entity = {
        "id": str(eid),
        "entity_type": "person",
        "canonical_name": "Sam",
        "aliases": ["Sammy"],
        "description": "Mom",
        "attributes": {"birthday": "May 1"},
        "is_core": True,
    }
    with (
        patch.object(object_links, "get_entity_by_id", return_value=fake_entity),
        patch.object(object_links, "get_conn", return_value=_FullDossierConn()),
    ):
        resp = client.get(f"/api/entities/{eid}/dossier")

    assert resp.status_code == 200
    body = resp.json()
    assert body["entity"]["canonical_name"] == "Sam"
    assert body["tasks"][0]["id"] == str(task_id)
    assert body["tasks"][0]["source_document_id"] == str(doc_id)
    assert body["list_items"][0]["id"] == str(item_id)
    assert body["documents"][0]["id"] == str(doc_id)
    assert body["documents"][0]["original_filename"] == "sam-passport.pdf"
    assert body["documents"][0]["ingested_at"] == now.isoformat()
    assert body["events"][0]["id"] == str(ev_id)
    assert body["events"][0]["event_date"] == "2026-06-15"
    # Canonical name + aliases both passed to SQL matching
    assert any(["sam", "sammy"] in p for p in captured_params)


def test_dossier_endpoint_returns_404_when_entity_missing():
    client = TestClient(app)
    with patch.object(object_links, "get_entity_by_id", return_value=None):
        resp = client.get(f"/api/entities/{uuid4()}/dossier")
    assert resp.status_code == 404


def test_find_matching_deals_for_item_name_handles_plurals_and_expiry():
    active_pie = {"id": str(uuid4()), "store": "Local Market", "item_name": "Fresh Baked Apple Pie", "sale_price": "$5.99", "is_expired": False}
    expired_pie = {"id": str(uuid4()), "store": "Lidl", "item_name": "Apple Pie", "sale_price": "$4.99", "is_expired": True}
    mushrooms = {"id": str(uuid4()), "store": "Local Market", "item_name": "Whole White Mushrooms", "sale_price": "$1.99", "is_expired": False}

    matches = kitchen_deals.find_matching_deals_for_item_name("apple pies", [active_pie, expired_pie, mushrooms])
    assert [m["id"] for m in matches] == [active_pie["id"]]


def test_add_list_items_auto_links_matching_active_deals():
    from app.schemas import ListItemInput
    from app.services import kitchen_lists

    list_id = uuid4()
    item_id = uuid4()
    deal_id = str(uuid4())
    now = datetime.now(timezone.utc)

    class _AddConn:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, sql, params=None):
            if "SELECT id, quantity, notes" in sql:
                return _FakeCursor([])
            if "INSERT INTO list_items" in sql:
                return _FakeCursor(
                    [
                        {
                            "id": item_id,
                            "list_id": list_id,
                            "name": "Apple Pies",
                            "quantity": None,
                            "section": "Bakery",
                            "checked": False,
                            "notes": None,
                            "added_by": "Alex",
                            "source_recipe_id": None,
                            "created_at": now,
                            "updated_at": now,
                        }
                    ]
                )
            return _FakeCursor([])

        def commit(self):
            pass

    fake_deals = [
        {"id": deal_id, "store": "Local Market", "item_name": "Fresh Baked Apple Pie", "sale_price": "$5.99", "is_expired": False}
    ]
    with (
        patch.object(kitchen_lists, "get_list_by_id", return_value={"id": str(list_id), "name": "Groceries", "list_type": "shopping"}),
        patch.object(kitchen_lists, "get_conn", return_value=_AddConn()),
        patch.object(kitchen_deals, "list_deals", return_value=fake_deals),
        patch.object(object_links, "create_link") as mock_create_link,
        patch.object(object_links, "resolve_links_for_sources", return_value={str(item_id): [{"target_id": deal_id, "relation": "on_sale_via", "label": "Local Market · $5.99"}]}),
    ):
        added = kitchen_lists.add_list_items(
            list_id,
            [ListItemInput(name="Apple Pies")],
            added_by="Alex",
            current_user="Alex",
            user_circles=["household"],
        )

    assert added is not None and len(added) == 1
    mock_create_link.assert_called_once_with(
        source_type="list_item",
        source_id=item_id,
        target_type="kitchen_deal",
        target_id=deal_id,
        relation="on_sale_via",
        metadata={"auto_matched": True},
    )
    assert added[0]["links"][0]["target_id"] == deal_id



