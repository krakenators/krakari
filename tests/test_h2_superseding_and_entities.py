"""Unit tests for Phase H2 fact superseding, scoped entities + hygiene, and first-person relevance boost."""

from __future__ import annotations

from contextlib import contextmanager
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest

from app.schemas import DiscoveredEntity
from app.services.entities import get_entity_by_id, is_noisy_stub_entity, list_entities, upsert_derived_entities
from app.services.ingest import clear_document_supersede, supersede_document
from app.services.search import apply_first_person_boost, has_first_person_intent, hybrid_search, query_events


def test_noisy_stub_entity_filter_blocks_generic_junk_and_keeps_real_entities():
    assert is_noisy_stub_entity(DiscoveredEntity(entity_type="provider", canonical_name="Store")) is True
    assert is_noisy_stub_entity(DiscoveredEntity(entity_type="provider", canonical_name="Invoice")) is True
    assert is_noisy_stub_entity(DiscoveredEntity(entity_type="asset", canonical_name="123456")) is True
    assert is_noisy_stub_entity(DiscoveredEntity(entity_type="place", canonical_name="AB")) is True

    assert is_noisy_stub_entity(DiscoveredEntity(entity_type="provider", canonical_name="Oakwood Animal Clinic")) is False
    assert is_noisy_stub_entity(DiscoveredEntity(entity_type="vehicle", canonical_name="2022 Subaru Outback")) is False
    assert is_noisy_stub_entity(DiscoveredEntity(entity_type="person", canonical_name="Sam")) is False

    # upsert_derived_entities skips noisy stubs without opening DB connections
    with patch("app.services.entities.get_conn") as mock_conn:
        res = upsert_derived_entities([DiscoveredEntity(entity_type="provider", canonical_name="Receipt")])
    assert res == []
    mock_conn.assert_not_called()


def test_entity_visibility_and_domain_scoping():
    ent_id = uuid4()
    private_ent = {
        "id": ent_id,
        "entity_type": "policy",
        "canonical_name": "Alex Personal Roth IRA",
        "aliases": [],
        "description": "Private brokerage",
        "attributes": {},
        "is_core": False,
        "visibility": "private",
        "domain": "finance",
        "owner_user": "Alex",
        "created_at": "2026-12-27T00:00:00Z",
        "updated_at": "2026-12-27T00:00:00Z",
    }

    @contextmanager
    def fake_conn():
        conn = MagicMock()
        cur = MagicMock()
        cur.fetchone.return_value = private_ent
        conn.execute.return_value = cur
        yield conn

    with patch("app.services.entities.get_conn", fake_conn):
        # Owner can see their private finance entity
        assert get_entity_by_id(ent_id, current_user="Alex", user_circles=["household", "parents"], enforce_scope=True) is not None
        # Different user cannot see Alex's private entity
        assert get_entity_by_id(ent_id, current_user="Sam", user_circles=["household", "parents"], enforce_scope=True) is None

    # Verify list_entities passes visibility & domain predicates to SQL
    captured_sql: list[tuple[str, tuple]] = []

    @contextmanager
    def fake_list_conn():
        conn = MagicMock()

        def _exec(sql, params=None):
            captured_sql.append((sql, params))
            cur = MagicMock()
            cur.fetchall.return_value = []
            return cur

        conn.execute.side_effect = _exec
        yield conn

    with patch("app.services.entities.get_conn", fake_list_conn):
        list_entities(current_user="Sam", user_circles=["household"], domain="household")

    assert len(captured_sql) == 1
    sql_text, params = captured_sql[0]
    assert "COALESCE(visibility, 'household') = ANY" in sql_text
    assert "COALESCE(domain, 'household') = %s" in sql_text
    assert params[0] == ["household"]
    assert params[3] == "household"


def test_hybrid_search_and_query_events_exclude_superseded_by_default():
    captured_queries: list[tuple[str, tuple]] = []

    @contextmanager
    def fake_conn():
        conn = MagicMock()

        def _exec(sql, params=None):
            captured_queries.append((sql, params))
            cur = MagicMock()
            cur.fetchall.return_value = []
            return cur

        conn.execute.side_effect = _exec
        yield conn

    with (
        patch("app.services.search.get_conn", fake_conn),
        patch("app.services.search._try_embed_query", return_value=None),
        patch("app.services.search.resolve_entity_name", return_value=None),
    ):
        hybrid_search("roof quote", current_user="Alex", user_circles=["household"])
        query_events("flight", current_user="Alex", user_circles=["household"])

    assert len(captured_queries) == 2
    for sql_text, _ in captured_queries:
        assert "sup.supersedes_document_id = d.id" in sql_text
        assert "sup.visibility = ANY" in sql_text
        assert "COALESCE(sup.domain, 'household') = COALESCE(d.domain, 'household')" in sql_text


def test_supersede_document_updates_column_and_creates_object_link():
    old_id = uuid4()
    new_id = uuid4()
    executed: list[str] = []

    @contextmanager
    def fake_conn():
        conn = MagicMock()

        def _exec(sql, params=None):
            executed.append(sql)
            cur = MagicMock()
            if "SELECT id, title" in sql:
                cur.fetchall.return_value = [
                    {
                        "id": old_id,
                        "title": "Flight Itinerary v1",
                        "status": "processed",
                        "visibility": "household",
                        "domain": "household",
                        "owner_user": "Alex",
                        "ingested_by": "Alex",
                        "supersedes_document_id": None,
                    },
                    {
                        "id": new_id,
                        "title": "Flight Itinerary v2 (Rescheduled)",
                        "status": "processed",
                        "visibility": "household",
                        "domain": "household",
                        "owner_user": "Alex",
                        "ingested_by": "Alex",
                        "supersedes_document_id": None,
                    },
                ]
            return cur

        conn.execute.side_effect = _exec
        yield conn

    with (
        patch("app.services.ingest.get_conn", fake_conn),
        patch("app.services.object_links.create_link") as mock_link,
    ):
        res = supersede_document(new_id, old_id, current_user="Alex", user_circles=["household"])

    assert res is not None
    assert res["ok"] is True
    assert res["active_now"] is True
    assert res["supersedes_document_id"] == str(old_id)
    assert any("SET supersedes_document_id" in s for s in executed)
    assert mock_link.called
    assert mock_link.call_args.kwargs["relation"] == "supersedes"


def test_supersede_document_blocks_private_over_household_cross_domain_failed_and_cycles():
    old_id = uuid4()
    new_id = uuid4()

    def _run_case(old_overrides: dict, new_overrides: dict, hops: dict | None = None, **kwargs):
        base_old = {
            "id": old_id,
            "title": "Old Doc",
            "status": "processed",
            "visibility": "household",
            "domain": "household",
            "owner_user": "Alex",
            "ingested_by": "Alex",
            "supersedes_document_id": None,
            **old_overrides,
        }
        base_new = {
            "id": new_id,
            "title": "New Doc",
            "status": "processed",
            "visibility": "household",
            "domain": "household",
            "owner_user": "Alex",
            "ingested_by": "Alex",
            "supersedes_document_id": None,
            **new_overrides,
        }

        @contextmanager
        def fake_conn():
            conn = MagicMock()

            def _exec(sql, params=None):
                cur = MagicMock()
                if "SELECT id, title" in sql:
                    cur.fetchall.return_value = [base_old, base_new]
                elif "SELECT supersedes_document_id FROM documents" in sql:
                    nxt = (hops or {}).get(params[0])
                    cur.fetchone.return_value = {"supersedes_document_id": nxt}
                return cur

            conn.execute.side_effect = _exec
            yield conn

        with patch("app.services.ingest.get_conn", fake_conn):
            return supersede_document(new_id, old_id, current_user="Alex", user_circles=["household"], **kwargs)

    # 1. Private doc cannot hide a shared household doc
    with pytest.raises(ValueError, match="narrower-visibility"):
        _run_case({"visibility": "household"}, {"visibility": "private"})

    # 2. Cross-domain superseding is blocked
    with pytest.raises(ValueError, match="different domains"):
        _run_case({"domain": "household"}, {"domain": "kitchen"})

    # 3. Failed doc cannot supersede a valid doc
    with pytest.raises(ValueError, match="failed document"):
        _run_case({}, {"status": "failed"})

    # 4. Already-linked doc won't silently overwrite its target unless force=True
    with pytest.raises(ValueError, match="already supersedes"):
        _run_case({}, {"supersedes_document_id": uuid4()})

    # 5. Cycle detection blocks A -> B -> A loop
    with pytest.raises(ValueError, match="cycle"):
        _run_case({"supersedes_document_id": new_id}, {})


def test_clear_document_supersede_restores_superseded_document():
    doc_id = uuid4()
    prev_old_id = uuid4()
    executed: list[str] = []

    @contextmanager
    def fake_conn():
        conn = MagicMock()

        def _exec(sql, params=None):
            executed.append(sql)
            cur = MagicMock()
            if "SELECT id, supersedes_document_id" in sql:
                cur.fetchone.return_value = {"id": doc_id, "supersedes_document_id": prev_old_id}
            return cur

        conn.execute.side_effect = _exec
        yield conn

    with patch("app.services.ingest.get_conn", fake_conn):
        res = clear_document_supersede(doc_id, current_user="Alex", user_circles=["household"])

    assert res == {
        "ok": True,
        "document_id": str(doc_id),
        "cleared_supersedes_document_id": str(prev_old_id),
    }
    assert any("SET supersedes_document_id = NULL" in s for s in executed)
    assert any("DELETE FROM object_links" in s for s in executed)


def test_first_person_relevance_boost_prioritizes_current_users_records():
    assert has_first_person_intent("when is my dentist appointment?") is True
    assert has_first_person_intent("what oil does my car take?") is True
    assert has_first_person_intent("what did I pay for the roof?") is True
    assert has_first_person_intent("when is Maple's rabies shot due?") is False

    items = [
        {"document_id": "d-sam", "title": "Sam Dentist Visit", "people": ["Sam"], "entities": ["Sam"], "owner_user": "Sam", "visibility": "household", "rrf_score": 0.032},
        {"document_id": "d-alex", "title": "Alex Dentist Visit", "people": ["Alex"], "entities": ["Alex"], "owner_user": "Alex", "visibility": "private", "rrf_score": 0.030},
    ]
    boosted = apply_first_person_boost(items, query="when is my dentist appointment?", current_user="Alex")
    assert boosted[0]["document_id"] == "d-alex"

    # Non-first-person query leaves original order untouched
    unchanged = apply_first_person_boost(items, query="when is the dentist appointment?", current_user="Alex")
    assert unchanged[0]["document_id"] == "d-sam"
