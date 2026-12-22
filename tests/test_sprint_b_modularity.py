"""Sprint B regression tests: AccessScope domain policies, TTL cache, registries, singletons, FTS fallback, migration 006 & modular splits."""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest

from app.config import get_settings
from app.embeddings import get_embedding_client
from app.llm import get_llm_client
from app.main import app
from app.registries import JobRegistry, ToolRegistry, ToolSpec
from app.security import AccessScope
from app.services import household as household_svc
from app.services.search import hybrid_search, query_events
from app.storage import get_storage


def test_access_scope_enforces_domain_policies_read_and_write():
    kid = AccessScope.from_user("kiddo", ["household"], is_admin=False)
    parent = AccessScope.from_user("Sam", ["household", "parents"], is_admin=False)
    admin = AccessScope.from_user("Alex", ["household", "parents", "admins"], is_admin=True)

    # Default policy restricts `finance` to ['parents']
    assert kid.can_read_domain_shared("household") is True
    assert kid.can_read_domain_shared("finance") is False
    assert kid.shared_circles_for_domain("finance") == []

    assert parent.can_read_domain_shared("finance") is True
    assert parent.shared_circles_for_domain("finance") == ["parents"]

    assert admin.can_read_domain_shared("finance") is True

    # Write validation enforces domain policy
    assert kid.validate_write(visibility="household", domain="household") == ("household", "household")
    assert kid.validate_write(visibility="private", domain="finance") == ("private", "finance")
    with pytest.raises(PermissionError):
        kid.validate_write(visibility="household", domain="finance")
    with pytest.raises(PermissionError):
        kid.validate_write(visibility="parents", domain="finance")

    assert parent.validate_write(visibility="parents", domain="finance") == ("parents", "finance")
    with pytest.raises(PermissionError):
        # Even a parent cannot accidentally share a finance doc to `household` when policy restricts to `parents`
        parent.validate_write(visibility="household", domain="finance")


def test_household_ttl_cache_hits_and_invalidates():
    household_svc.invalidate_household_cache()
    db_calls = 0

    @contextmanager
    def fake_conn():
        nonlocal db_calls
        db_calls += 1
        conn = MagicMock()
        conn.execute.return_value.fetchall.return_value = [
            {
                "username": "alex",
                "display_name": "Alex",
                "circles": ["admins", "parents", "household"],
                "is_admin": True,
                "active": True,
                "created_at": None,
                "updated_at": None,
            }
        ]
        yield conn

    with (
        patch("app.services.household.is_pool_initialized", return_value=True),
        patch("app.services.household.get_conn", fake_conn),
    ):
        first = household_svc.list_household_members()
        second = household_svc.list_household_members()
        assert len(first) == 1
        assert len(second) == 1
        assert db_calls == 1  # Second call served from TTL cache

        household_svc.invalidate_household_cache()
        third = household_svc.list_household_members()
        assert len(third) == 1
        assert db_calls == 2
    household_svc.invalidate_household_cache()


def test_tool_and_job_registries():
    tr = ToolRegistry()
    tr.register(
        ToolSpec(
            name="search_finance_ledger",
            schema={"type": "function", "function": {"name": "search_finance_ledger"}},
            handler=lambda args, ctx: {"ok": True, "q": args.get("q"), "user": ctx.get("current_user")},
            domain="finance",
            label="Checking finance ledger",
            capture_only=False,
            prompt_snippet="Use search_finance_ledger for exact account totals.",
        )
    )
    tr.register(
        ToolSpec(
            name="save_research_brief",
            schema={"type": "function", "function": {"name": "save_research_brief"}},
            handler=lambda args, ctx: {"saved": True},
            domain="research",
            capture_only=True,
        )
    )

    assert len(tr.list_schemas(allow_capture=False)) == 1
    assert len(tr.list_schemas(allow_capture=True)) == 2
    assert len(tr.list_schemas(allow_capture=True, domains={"finance"})) == 1
    assert tr.tool_labels()["search_finance_ledger"] == "Checking finance ledger"
    assert "account totals" in tr.system_prompt_snippets(domains={"finance"})
    assert tr.dispatch("search_finance_ledger", {"q": "ira"}, {"current_user": "Alex"}) == {
        "ok": True,
        "q": "ira",
        "user": "Alex",
    }

    jr = JobRegistry()
    seen: list[tuple[str, str]] = []
    jr.register("deep_research", lambda doc_id: seen.append(("research", str(doc_id))))
    jr.set_default(lambda doc_id: seen.append(("default", str(doc_id))))
    jr.dispatch("deep_research", "abc")
    jr.dispatch("unknown_job", "xyz")
    assert seen == [("research", "abc"), ("default", "xyz")]


def test_singleton_clients_reuse_and_refresh_on_settings_change(monkeypatch):
    get_settings.cache_clear()
    try:
        e1 = get_embedding_client()
        e2 = get_embedding_client()
        assert e1 is e2

        l1 = get_llm_client()
        l2 = get_llm_client()
        assert l1 is l2

        s1 = get_storage()
        s2 = get_storage()
        assert s1 is s2

        monkeypatch.setenv("EMBEDDING_MODEL", "text-embedding-3-small")
        get_settings.cache_clear()
        e3 = get_embedding_client()
        assert e3 is not e1
        assert e3.model == "text-embedding-3-small"
    finally:
        get_settings.cache_clear()


def test_hybrid_search_and_events_graceful_fts_fallback_when_embedder_offline():
    fake_chunk = {
        "document_id": uuid4(),
        "title": "Furnace Filter Spec",
        "doc_date": None,
        "ingested_at": None,
        "source_type": "note",
        "category": "home",
        "people": [],
        "entities": ["Carrier Furnace"],
        "tags": [],
        "s3_bucket": None,
        "s3_key": None,
        "visibility": "household",
        "domain": "household",
        "owner_user": "Alex",
        "chunk_index": 0,
        "content": "Uses 16x25x1 MERV 11 furnace filter.",
        "rrf_score": 0.42,
        "keyword_match": True,
        "cosine_similarity": None,
    }
    fake_event = {
        "id": uuid4(),
        "document_id": fake_chunk["document_id"],
        "event_date": "2026-12-01",
        "date_precision": "day",
        "people": [],
        "entities": ["Carrier Furnace"],
        "category": "home_maintenance",
        "title": "Replaced furnace filter",
        "provider_or_location": None,
        "details": "16x25x1 MERV 11",
        "document_title": "Furnace Filter Spec",
        "source_type": "note",
        "s3_bucket": None,
        "s3_key": None,
        "visibility": "household",
        "domain": "household",
        "owner_user": "Alex",
        "similarity": None,
    }

    @contextmanager
    def fake_conn_chunks():
        conn = MagicMock()
        conn.execute.return_value.fetchall.return_value = [fake_chunk]
        yield conn

    @contextmanager
    def fake_conn_events():
        conn = MagicMock()
        conn.execute.return_value.fetchall.return_value = [fake_event]
        yield conn

    broken_embedder = MagicMock()
    broken_embedder.embed_query.side_effect = RuntimeError("Connection refused: Ollama restarting")

    with (
        patch("app.services.search.get_embedding_client", return_value=broken_embedder),
        patch("app.services.search.resolve_entity_name", return_value=None),
        patch("app.services.search.get_conn", fake_conn_chunks),
    ):
        chunks = hybrid_search("furnace filter", current_user="Alex", user_circles=["household"])
        assert len(chunks) == 1
        assert chunks[0]["title"] == "Furnace Filter Spec"

    with (
        patch("app.services.search.get_embedding_client", return_value=broken_embedder),
        patch("app.services.search.resolve_entity_name", return_value=None),
        patch("app.services.search.get_conn", fake_conn_events),
    ):
        events = query_events("furnace filter", current_user="Alex", user_circles=["household"])
        assert len(events) == 1
        assert events[0]["title"] == "Replaced furnace filter"


def test_migration_006_and_modular_router_mounts():
    root = Path(__file__).resolve().parents[1]
    sql_path = root / "migrations" / "006_modularity_indexes_and_scoping.sql"
    rev_path = root / "alembic" / "versions" / "006_modularity_indexes_and_scoping.py"
    assert sql_path.is_file()
    assert rev_path.is_file()

    sql = sql_path.read_text(encoding="utf-8")
    assert "idx_events_document_id" in sql
    assert "idx_tasks_status_snoozed" in sql
    assert "idx_tasks_entities_gin" in sql
    assert "idx_entities_domain_visibility" in sql
    assert "idx_chat_threads_owner_domain" in sql

    paths = set(app.openapi()["paths"].keys())
    for expected in (
        "/health",
        "/api/health",
        "/documents",
        "/api/documents",
        "/api/config",
        "/api/threads",
        "/api/entities",
        "/api/tasks",
        "/api/lists",
        "/api/pantry",
        "/api/recipes",
        "/api/household/config",
        "/api/mcp/servers",
    ):
        assert expected in paths, f"Missing expected route {expected}"


def test_hydrate_thread_captures_scopes_documents_by_viewer_circles():
    from app.services.chat import _hydrate_thread_captures

    doc_id = str(uuid4())
    captured_params: list[tuple] = []

    @contextmanager
    def fake_conn():
        conn = MagicMock()

        def _exec(sql, params=None):
            captured_params.append(params or ())
            res = MagicMock()
            if "FROM documents" in str(sql):
                res.fetchall.return_value = [
                    {
                        "id": doc_id,
                        "title": "Roof Quote.pdf",
                        "summary": "Roof replacement quote",
                        "category": "home_maintenance",
                        "people": [],
                        "entities": [],
                        "tags": [],
                        "s3_key": "dev/roof.pdf",
                        "status": "ready",
                        "error_message": None,
                        "progress_stage": "ready",
                        "progress_detail": None,
                        "visibility": "household",
                        "domain": "household",
                        "owner_user": "Alex",
                        "external_source": None,
                        "external_id": None,
                        "external_url": None,
                    }
                ]
            else:
                res.fetchall.return_value = []
            return res

        conn.execute.side_effect = _exec
        yield conn

    messages = [
        {
            "id": str(uuid4()),
            "role": "assistant",
            "content": "Queued upload",
            "metadata": {"captures": [{"document_id": doc_id, "status": "queued"}]},
        }
    ]
    with patch("app.services.chat.get_conn", fake_conn):
        hydrated = _hydrate_thread_captures(messages, viewer_user="Alex", viewer_circles=["household", "parents"])

    assert hydrated[0]["metadata"]["captures"][0]["status"] == "ready"
    assert hydrated[0]["metadata"]["captures"][0]["title"] == "Roof Quote.pdf"
    assert "household" in captured_params[0][1]
    assert "private" not in captured_params[0][1]


def test_embedding_client_uses_long_batch_timeout_and_short_query_timeout():
    from types import SimpleNamespace
    from app.embeddings import EmbeddingClient

    client = EmbeddingClient()
    recorded_calls: list[dict] = []

    def _fake_create(**kwargs):
        recorded_calls.append(kwargs)
        n = len(kwargs["input"]) if isinstance(kwargs["input"], list) else 1
        data = [SimpleNamespace(index=i, embedding=[0.1, 0.2]) for i in range(n)]
        return SimpleNamespace(data=data)

    client._client = SimpleNamespace(embeddings=SimpleNamespace(create=_fake_create))

    vecs = client.embed_documents([f"chunk {i}" for i in range(3)])
    assert len(vecs) == 3
    # Default local Ollama uses batch_size=1 (serial CPU slot) with 120s timeout
    assert len(recorded_calls) == 3
    assert len(recorded_calls[0]["input"]) == 1
    assert recorded_calls[0]["timeout"] == 120.0

    qvec = client.embed_query("roof quote")
    assert qvec == [0.1, 0.2]
    assert recorded_calls[3]["timeout"] == 15.0


def test_multi_file_capture_in_thread_endpoint_batches_uploads():
    from fastapi.testclient import TestClient
    from app.schemas import IngestResponse

    thread_id = uuid4()
    seen_attachments: list[dict] = []

    def fake_ingest_file_from_path(**kwargs):
        seen_attachments.append(kwargs)
        return IngestResponse(
            document_id=uuid4(),
            deduplicated=False,
            status="queued",
            progress_stage="queued",
            title=kwargs["filename"],
            category=kwargs.get("category") or "pet",
            visibility=kwargs.get("visibility") or "household",
            domain=kwargs.get("domain") or "household",
            owner_user=kwargs.get("owner_user"),
        )

    fake_thread = {
        "id": thread_id,
        "owner_user": "Alex",
        "title": "New Chat",
        "tuning_context": {},
        "is_shared": False,
        "archived": False,
        "created_at": "2026-12-14T00:00:00Z",
        "updated_at": "2026-12-14T00:00:00Z",
        "messages": [],
    }

    @contextmanager
    def fake_conn():
        conn = MagicMock()
        user_msg = {
            "id": uuid4(),
            "thread_id": thread_id,
            "role": "user",
            "content": "Attached 2 files: invoice.pdf, rabies.jpg\nMaple vet visit",
            "sources": [],
            "tool_calls": [],
            "metadata": {},
            "created_at": "2026-12-14T00:00:00Z",
        }
        asst_msg = {
            "id": uuid4(),
            "thread_id": thread_id,
            "role": "assistant",
            "content": "Uploaded 2 files",
            "sources": [],
            "tool_calls": [],
            "metadata": {"captures": [{"document_id": str(uuid4())}, {"document_id": str(uuid4())}]},
            "created_at": "2026-12-14T00:00:00Z",
        }
        updated_thread = {k: v for k, v in fake_thread.items() if k != "messages"}
        updated_thread["title"] = "Buddy vet visit"
        res_user = MagicMock()
        res_user.fetchone.return_value = user_msg
        res_asst = MagicMock()
        res_asst.fetchone.return_value = asst_msg
        res_thread = MagicMock()
        res_thread.fetchone.return_value = updated_thread
        conn.execute.side_effect = [res_user, res_asst, res_thread]
        yield conn

    client = TestClient(app)
    with (
        patch("app.services.chat.get_thread", return_value=fake_thread),
        patch("app.services.chat.ingest_file_from_path", side_effect=fake_ingest_file_from_path),
        patch("app.services.chat.get_conn", fake_conn),
    ):
        resp = client.post(
            f"/api/threads/{thread_id}/capture",
            data={"text": "Buddy vet visit", "visibility": "household", "domain": "household"},
            files=[
                ("files", ("invoice.pdf", b"%PDF-1.4 vet invoice", "application/pdf")),
                ("files", ("rabies.jpg", b"\xff\xd8\xff\xe0fakejpeg", "image/jpeg")),
            ],
        )

    assert resp.status_code == 200, resp.text
    assert len(seen_attachments) == 2
    assert [a["filename"] for a in seen_attachments] == ["invoice.pdf", "rabies.jpg"]
    # Shared context passed as caption to both files in the multi-file bundle
    assert all(a["caption"] == "Buddy vet visit" for a in seen_attachments)
    assert all(a["title"] is None for a in seen_attachments)
