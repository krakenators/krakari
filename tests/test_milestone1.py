from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

from fastapi.testclient import TestClient

from app.auth import get_current_user, normalize_user
from app.llm import RAG_TOOLS, LLMClient, _build_tuning_block, friendly_tool_label
from app.main import app
from app.schemas import DiscoveredEntity, EntityCreate, ExtractionResult
from app.services.chat import _merge_tuning, select_relevant_sources
from app.services.entities import (
    DURABLE_AUTO_CREATE_TYPES,
    _clean_attributes,
    _normalize_entity_phrase,
    build_entity_embedding_text,
    entity_to_person_out,
)
from app.services.ingest import _guess_image_mime, _is_image_file
from app.services.search import filter_relevant_chunks
from app.services.insights import EXPIRY_PATTERN, INTERVAL_MONTHS_PATTERN, parse_fuzzy_date


def test_migration_002_sql_and_revision_present() -> None:
    root = Path(__file__).resolve().parents[1]
    sql_path = root / "migrations" / "002_ontology_and_chat.sql"
    rev_path = root / "alembic" / "versions" / "002_ontology_and_chat.py"
    assert sql_path.exists()
    assert rev_path.exists()

    sql = sql_path.read_text(encoding="utf-8")
    for required in (
        "CREATE TABLE IF NOT EXISTS entities",
        "INSERT INTO entities",
        "ALTER TABLE documents",
        "ALTER TABLE events",
        "CREATE TABLE IF NOT EXISTS chat_threads",
        "CREATE TABLE IF NOT EXISTS chat_messages",
        "idx_entities_embedding_hnsw",
        "idx_chat_threads_owner_updated",
    ):
        assert required in sql

    rev_text = rev_path.read_text(encoding="utf-8")
    assert 'revision = "002_ontology_and_chat"' in rev_text
    assert 'down_revision = "001_initial_schema"' in rev_text


def test_auth_user_resolution() -> None:
    assert normalize_user(None) == "Alex"
    assert normalize_user("") == "Alex"
    assert normalize_user("sam") == "Sam"
    assert normalize_user(" ALEX ") == "Alex"
    assert normalize_user("GuestUser") == "GuestUser"
    assert get_current_user(remote_user="sam", x_family_user="Alex") == "Sam"
    assert get_current_user(remote_user=None, x_family_user="sam") == "Sam"
    assert get_current_user(remote_user=None, x_family_user=None) == "Alex"


def test_entity_embedding_text_and_person_compat() -> None:
    text = build_entity_embedding_text(
        canonical_name="Buddy",
        entity_type="pet",
        aliases=["Buddy Sugar", "Mapley"],
        description="Labrador Retriever",
        attributes={"microchip": "985112004519823", "vet": "Paws & Claws"},
    )
    assert "Buddy (pet)" in text
    assert "Buddy Sugar" in text
    assert "985112004519823" in text

    now = datetime.now(timezone.utc)
    person = entity_to_person_out(
        {
            "id": uuid4(),
            "canonical_name": "Alex",
            "aliases": ["your-org"],
            "description": "Self",
            "attributes": {"birth_date": "1990-04-19", "notes": "Primary", "relationship": "Self"},
            "created_at": now,
            "updated_at": now,
        }
    )
    assert person["birth_date"] == date(1990, 4, 19)
    assert person["relationship"] == "Self"
    assert person["notes"] == "Primary"


def test_rag_tools_include_lookup_entity() -> None:
    tool_names = [t["function"]["name"] for t in RAG_TOOLS]
    assert tool_names == ["query_events", "hybrid_search", "get_document", "lookup_entity"]


def test_tuning_helpers() -> None:
    merged = _merge_tuning(
        {"focus_entities": ["Alex"], "style": "concise"},
        {"style": "timeline", "focus_category": "medical"},
    )
    assert merged == {
        "focus_entities": ["Alex"],
        "style": "timeline",
        "focus_category": "medical",
    }
    block = _build_tuning_block(merged)
    assert "Alex" in block
    assert "medical" in block
    assert "reverse-chronological timeline" in block


def test_insights_date_and_expiry_parsing() -> None:
    assert parse_fuzzy_date("2028-05-19") == date(2028, 5, 19)
    assert parse_fuzzy_date("May 19, 2028") == date(2028, 5, 19)
    assert parse_fuzzy_date("Feb 2027") == date(2027, 2, 1)
    assert parse_fuzzy_date("not-a-date") is None

    m1 = EXPIRY_PATTERN.search("3-year rabies vaccination (valid through May 2028)")
    assert m1 is not None
    assert parse_fuzzy_date(m1.group("date")) == date(2028, 5, 1)

    m2 = EXPIRY_PATTERN.search("Next replacement due around Feb 2027.")
    assert m2 is not None
    assert parse_fuzzy_date(m2.group("date")) == date(2027, 2, 1)

    m3 = INTERVAL_MONTHS_PATTERN.search("should be replaced every 6 months")
    assert m3 is not None
    assert int(m3.group("months")) == 6


def test_extraction_schema_supports_entities() -> None:
    raw = """
    {
      "title": "Subaru Oil Change",
      "summary": "Synthetic oil change on 2022 Subaru Outback.",
      "doc_date": "2026-01-20",
      "category": "car",
      "people": ["Alex"],
      "entities": ["Alex", "2022 Subaru Outback", "Precision Auto"],
      "tags": ["oil-change"],
      "events": [
        {
          "event_date": "2026-01-20",
          "date_precision": "day",
          "people": ["Alex"],
          "entities": ["2022 Subaru Outback"],
          "category": "car_service",
          "title": "Synthetic oil change",
          "provider_or_location": "Precision Auto",
          "details": "$112.50"
        }
      ]
    }
    """
    parsed = ExtractionResult.model_validate_json(raw)
    assert "2022 Subaru Outback" in parsed.entities
    assert parsed.events[0].entities == ["2022 Subaru Outback"]


def test_entity_create_validation() -> None:
    ent = EntityCreate(
        entity_type="vehicle",
        canonical_name="2022 Subaru Outback",
        aliases=["Subaru", "Outback"],
        attributes={"vin": "4S4BTGPD1N3123456"},
        is_core=True,
    )
    assert ent.entity_type == "vehicle"
    assert ent.is_core is True


def test_generate_thread_title_fallback_without_llm() -> None:
    llm = LLMClient()
    llm._client = None
    title = llm.generate_thread_title("When was the last time Alex went to the doctor?")
    assert title == "When was the last time Alex went to the doctor?"


def test_api_config_and_proxied_file_download() -> None:
    doc_id = uuid4()

    class FakeBody:
        def __init__(self, payload: bytes) -> None:
            self._payload = payload
            self.closed = False

        def iter_chunks(self, chunk_size: int = 65536):
            yield self._payload

        def close(self) -> None:
            self.closed = True

    fake_body = FakeBody(b"%PDF-1.4 fake-pdf-bytes")
    fake_row = {
        "id": doc_id,
        "title": "After Visit Summary",
        "s3_bucket": "family-docs",
        "s3_key": "dev/uploads/2026/08/abc_oakwood.pdf",
        "mime_type": "application/pdf",
        "metadata": {"original_filename": "oakwood_avs.pdf"},
    }

    fake_conn = MagicMock()
    fake_conn.execute.return_value.fetchone.return_value = fake_row
    fake_cm = MagicMock()
    fake_cm.__enter__.return_value = fake_conn
    fake_cm.__exit__.return_value = None

    with (
        patch("app.main.init_pool"),
        patch("app.main.close_pool"),
        patch("app.routers.documents.get_conn", return_value=fake_cm),
        patch("app.routers.documents.get_storage") as mock_storage_fn,
    ):
        mock_storage = mock_storage_fn.return_value
        mock_storage.enabled = True
        mock_storage.get_object_stream.return_value = (fake_body, "application/pdf", len(b"%PDF-1.4 fake-pdf-bytes"))

        with TestClient(app) as client:
            cfg = client.get("/api/config", headers={"X-Family-User": "sam"})
            assert cfg.status_code == 200
            body = cfg.json()
            assert body["current_user"] == "Sam"
            assert body["profiles"] == ["Alex", "Sam"]
            assert body["features"]["vision_ocr"] is False
            assert body["features"]["tasks"] is True
            assert body["features"]["kitchen"] is True

            resp = client.get(f"/api/documents/{doc_id}/file?download=true")
            assert resp.status_code == 200
            assert resp.content == b"%PDF-1.4 fake-pdf-bytes"
            assert resp.headers["content-type"] == "application/pdf"
            assert 'attachment; filename="oakwood_avs.pdf"' in resp.headers["content-disposition"]
            assert fake_body.closed is True


def test_api_threads_and_entities_routes_scoped_by_user() -> None:
    now = datetime.now(timezone.utc)
    thread_id = uuid4()
    entity_id = uuid4()

    fake_thread = {
        "id": thread_id,
        "owner_user": "Sam",
        "title": "New Chat",
        "tuning_context": {},
        "is_shared": False,
        "archived": False,
        "created_at": now,
        "updated_at": now,
        "message_count": 0,
    }
    fake_entity = {
        "id": entity_id,
        "entity_type": "asset",
        "canonical_name": "Carrier Furnace",
        "aliases": ["Furnace"],
        "description": "Home gas furnace",
        "attributes": {"filter_size": "16x25x4 MERV 11"},
        "is_core": True,
        "created_at": now,
        "updated_at": now,
    }

    with (
        patch("app.main.init_pool"),
        patch("app.main.close_pool"),
        patch("app.routers.chat.create_thread", return_value=fake_thread) as mock_create_thread,
        patch("app.routers.chat.list_threads", return_value=[fake_thread]) as mock_list_threads,
        patch("app.routers.entities.create_entity", return_value=fake_entity),
        patch("app.routers.events.get_insights", return_value={"upcoming": [], "recent_events": [], "suggested_prompts": []}),
    ):
        with TestClient(app) as client:
            r1 = client.post("/api/threads", json={"title": "New Chat"}, headers={"X-Family-User": "sam"})
            assert r1.status_code == 201
            assert mock_create_thread.call_args.kwargs["owner_user"] == "Sam"

            r2 = client.get("/api/threads", headers={"X-Family-User": "sam"})
            assert r2.status_code == 200
            assert len(r2.json()) == 1
            assert mock_list_threads.call_args.kwargs["owner_user"] == "Sam"

            r3 = client.post(
                "/api/entities",
                json={
                    "entity_type": "asset",
                    "canonical_name": "Carrier Furnace",
                    "aliases": ["Furnace"],
                    "attributes": {"filter_size": "16x25x4 MERV 11"},
                    "is_core": True,
                },
            )
            assert r3.status_code == 201
            assert r3.json()["canonical_name"] == "Carrier Furnace"

            r4 = client.get("/api/insights")
            assert r4.status_code == 200
            assert {"upcoming", "recent_events", "suggested_prompts"}.issubset(set(r4.json().keys()))


def test_spa_fallback_and_api_404(tmp_path: Path) -> None:
    (tmp_path / "index.html").write_text("<html><body>Family Brain SPA</body></html>", encoding="utf-8")
    (tmp_path / "manifest.webmanifest").write_text('{"name":"Family Brain"}', encoding="utf-8")

    with (
        patch("app.main.init_pool"),
        patch("app.main.close_pool"),
        patch("app.main._resolve_static_dir", return_value=tmp_path.resolve()),
    ):
        with TestClient(app) as client:
            root = client.get("/")
            assert root.status_code == 200
            assert "Family Brain SPA" in root.text

            deep_link = client.get("/chat/12345")
            assert deep_link.status_code == 200
            assert "Family Brain SPA" in deep_link.text

            manifest = client.get("/manifest.webmanifest")
            assert manifest.status_code == 200
            assert '"Family Brain"' in manifest.text

            missing_api = client.get("/api/nonexistent-endpoint")
            assert missing_api.status_code == 404
            assert missing_api.json()["detail"] == "Not found"


def test_discovered_entity_schema_and_attribute_cleaning() -> None:
    parsed = ExtractionResult.model_validate_json(
        """
        {
          "title": "Purchase of 2021 Subaru Outback",
          "summary": "Alex bought a 2021 Subaru Outback.",
          "doc_date": "2026-12-06",
          "category": "car",
          "people": ["Alex"],
          "entities": ["Alex", "2021 Subaru Outback"],
          "tags": ["car-purchase"],
          "events": [],
          "discovered_entities": [
            {
              "entity_type": "vehicle",
              "canonical_name": "2021 Subaru Outback",
              "aliases": ["Subaru Outback"],
              "description": "Household SUV",
              "attributes": {"owner": "Alex", "year": "2022", "vin": "unknown", "empty": ""}
            }
          ]
        }
        """
    )
    assert len(parsed.discovered_entities) == 1
    ent = parsed.discovered_entities[0]
    assert isinstance(ent, DiscoveredEntity)
    assert ent.entity_type in DURABLE_AUTO_CREATE_TYPES
    assert "person" not in DURABLE_AUTO_CREATE_TYPES
    assert _clean_attributes(ent.attributes) == {"owner": "Alex", "year": "2022"}


def test_lookup_entity_tool_allows_entity_type_only() -> None:
    lookup_tool = next(t for t in RAG_TOOLS if t["function"]["name"] == "lookup_entity")
    assert lookup_tool["function"]["parameters"]["required"] == []
    assert "entity_type" in lookup_tool["function"]["parameters"]["properties"]


def test_quick_wins_normalization_vision_helpers_and_stream_labels() -> None:
    assert _normalize_entity_phrase("Paws & Claws Vet Clinic") == _normalize_entity_phrase(
        "Paws and Claws Veterinary Clinic"
    )
    assert _is_image_file("paint_can.JPG", None) is True
    assert _is_image_file("receipt.pdf", "application/pdf") is False
    assert _guess_image_mime("label.webp", None) == "image/webp"
    assert "vehicles" in friendly_tool_label("lookup_entity", {"entity_type": "vehicle"})
    assert "Alex" in friendly_tool_label("query_events", {"person": "Alex"})


def test_api_merge_entity_and_stream_endpoint() -> None:
    now = datetime.now(timezone.utc)
    src_id = uuid4()
    tgt_id = uuid4()
    thread_id = uuid4()
    merged = {
        "id": tgt_id,
        "entity_type": "vehicle",
        "canonical_name": "2022 Subaru Outback",
        "aliases": ["Subaru", "Subaru Outback"],
        "description": "Family SUV",
        "attributes": {"owner": "Alex"},
        "is_core": True,
        "created_at": now,
        "updated_at": now,
    }

    def fake_stream(thread_id, owner_user, payload, user_circles=None):
        yield 'data: {"type":"status","tool":"lookup_entity","label":"Checking Household Directory (vehicles)…"}' + "\n\n"
        yield 'data: {"type":"token","text":"You own a 2022 Subaru Outback."}' + "\n\n"

    with (
        patch("app.main.init_pool"),
        patch("app.main.close_pool"),
        patch("app.routers.entities.merge_entities", return_value=merged),
        patch("app.routers.chat.stream_thread_message", side_effect=fake_stream),
    ):
        with TestClient(app) as client:
            r = client.post(f"/api/entities/{src_id}/merge", json={"target_id": str(tgt_id)})
            assert r.status_code == 200
            assert r.json()["canonical_name"] == "2022 Subaru Outback"

            s = client.post(
                f"/api/threads/{thread_id}/messages/stream",
                json={"content": "What cars do I own?"},
                headers={"X-Family-User": "Alex"},
            )
            assert s.status_code == 200
            assert "text/event-stream" in s.headers["content-type"]
            assert "Checking Household Directory (vehicles)" in s.text
            assert "2022 Subaru Outback" in s.text


def test_search_relevance_dropoff_and_source_filtering() -> None:
    chunks = [
        {"document_id": "d1", "cosine_similarity": 0.82, "keyword_match": False},
        {"document_id": "d2", "cosine_similarity": 0.74, "keyword_match": False},
        {"document_id": "d3", "cosine_similarity": 0.56, "keyword_match": False},  # dropped (>0.14 below 0.82)
        {"document_id": "d4", "cosine_similarity": 0.45, "keyword_match": True},   # kept (keyword match)
    ]
    kept = filter_relevant_chunks(chunks, relative_dropoff=0.14)
    assert [c["document_id"] for c in kept] == ["d1", "d2", "d4"]

    collected = {
        "d1": {"document_id": "d1", "title": "Oakwood Primary Care AVS", "event_date": "2026-08-22", "_score": 2.8},
        "d2": {"document_id": "d2", "title": "Lawn Aeration Fall 2025", "event_date": "2025-09-27", "_score": 1.6},
    }
    cited = select_relevant_sources(
        collected,
        "Alex last visited Dr. Patel at Oakwood Primary Care on August 22, 2026.",
    )
    assert [s["document_id"] for s in cited] == ["d1"]

    none_found = select_relevant_sources(
        collected,
        "There is no record of Veer having his teeth cleaned.",
    )
    assert none_found == []


def test_api_paperless_webhook_route() -> None:
    doc_id = uuid4()
    fake_resp = {
        "document_id": doc_id,
        "deduplicated": False,
        "status": "processed",
        "title": "Roof Replacement Quote",
        "category": "home",
        "people": [],
        "entities": ["Roof"],
        "tags": ["paperless"],
        "chunks_created": 4,
        "events_created": 1,
        "events": [],
        "derived_entities": [],
        "s3_key": None,
    }
    from app.config import get_settings

    with (
        patch.dict("os.environ", {"PAPERLESS_WEBHOOK_SECRET": "test-webhook-secret"}),
        patch("app.main.init_pool"),
        patch("app.main.close_pool"),
        patch("app.routers.documents.ingest_paperless_document", return_value=fake_resp) as mock_pl,
    ):
        get_settings.cache_clear()
        try:
            with TestClient(app) as client:
                r = client.post(
                    "/api/webhooks/paperless",
                    headers={"X-Paperless-Secret": "test-webhook-secret"},
                    json={
                        "paperless_id": 42,
                        "title": "Roof Replacement Quote",
                        "content": "Total quote $18,500 for architectural shingles.",
                        "correspondent": "Summit Roofing",
                        "paperless_url": "http://paperless.example.com/documents/42/details",
                    },
                )
                assert r.status_code == 200
                assert r.json()["title"] == "Roof Replacement Quote"
                assert mock_pl.called
        finally:
            get_settings.cache_clear()


def test_conversational_capture_tools_and_history_context() -> None:
    from app.schemas import IngestResponse
    from app.services.chat import _build_tool_executor, _format_history_for_llm

    doc_id = uuid4()
    fake_ingest = IngestResponse(
        document_id=doc_id,
        title="Selected Anchor Remodeling Option 2",
        summary="Chose Landmark Pro option for $16,800.",
        category="home",
        entities=["Anchor Remodeling LLC"],
        events_created=1,
    )

    # Read-only mode (/ask) rejects capture tools
    ro_exec = _build_tool_executor("test", {}, allow_capture=False)
    assert "error" in ro_exec("save_note", {"text": "Test note"})
    assert "error" in ro_exec("offer_quick_replies", {"options": ["A", "B"]})

    # Conversational mode supports offer_quick_replies, save_note, and update_note
    captures: list[dict] = []
    quick_replies: list[str] = []
    conv_exec = _build_tool_executor(
        "We chose Anchor Remodeling",
        {},
        current_user="Alex",
        collected_captures=captures,
        collected_quick_replies=quick_replies,
        allow_capture=True,
    )

    qr_res = conv_exec(
        "offer_quick_replies",
        {"options": ["Option 1 ($14k)", "Option 2 ($16.8k)", "option 1 ($14k)", "Save note as-is"]},
    )
    assert qr_res["ok"] is True
    assert quick_replies == ["Option 1 ($14k)", "Option 2 ($16.8k)", "Save note as-is"]

    with patch("app.services.chat.ingest_note", return_value=fake_ingest) as mock_save:
        saved = conv_exec(
            "save_note",
            {
                "text": "Selected Anchor Remodeling Option 2 (Landmark Pro) for $16,800.",
                "title": "Selected Anchor Remodeling Option 2",
                "category": "home",
                "related_document_id": "0f94ec45-c3de-4baa-8513-fb1e3ca436b1",
            },
        )
        assert saved["saved"] is True
        assert saved["document_id"] == str(doc_id)
        assert len(captures) == 1
        assert mock_save.call_args.args[0].ingested_by == "Alex"
        assert mock_save.call_args.args[0].metadata["related_document_id"] == "0f94ec45-c3de-4baa-8513-fb1e3ca436b1"

    # History formatter injects saved record IDs for follow-up update_note calls
    history = _format_history_for_llm(
        [
            {"role": "user", "content": "We picked Option 2"},
            {
                "role": "assistant",
                "content": "Saved your choice!",
                "metadata": {"captures": [{"document_id": str(doc_id), "title": "Selected Anchor Remodeling Option 2"}]},
            },
        ]
    )
    assert len(history) == 2
    assert f"document_id={doc_id}" in history[1]["content"]


def test_api_refine_and_thread_capture_routes() -> None:
    doc_id = uuid4()
    thread_id = uuid4()
    now = datetime.now(timezone.utc)

    fake_refined = {
        "document_id": doc_id,
        "deduplicated": False,
        "updated": True,
        "status": "processed",
        "title": "Anchor Roof Decision - Landmark Pro",
        "summary": "Selected Landmark Pro tier.",
        "category": "home",
        "people": ["Alex"],
        "entities": ["Alex", "Anchor Remodeling LLC"],
        "tags": ["roofing"],
        "chunks_created": 1,
        "events_created": 1,
        "events": [],
        "derived_entities": [],
        "s3_key": None,
    }
    fake_turn = {
        "thread": {
            "id": thread_id,
            "owner_user": "Alex",
            "title": "Anchor Roof Decision",
            "tuning_context": {},
            "is_shared": False,
            "archived": False,
            "created_at": now,
            "updated_at": now,
            "message_count": 2,
        },
        "user_message": {
            "id": uuid4(),
            "thread_id": thread_id,
            "role": "user",
            "content": "We picked Option 2",
            "sources": [],
            "tool_calls": [],
            "metadata": {"save_verbatim": True},
            "created_at": now,
        },
        "assistant_message": {
            "id": uuid4(),
            "thread_id": thread_id,
            "role": "assistant",
            "content": "Saved **Anchor Roof Decision** to Family Brain.",
            "sources": [],
            "tool_calls": [],
            "metadata": {"captures": [fake_refined]},
            "created_at": now,
        },
    }

    with (
        patch("app.main.init_pool"),
        patch("app.main.close_pool"),
        patch("app.routers.documents.refine_document", return_value=fake_refined) as mock_refine,
        patch("app.routers.chat.capture_in_thread", return_value=fake_turn) as mock_cap,
    ):
        with TestClient(app) as client:
            r1 = client.post(
                f"/api/documents/{doc_id}/refine",
                json={"text": "Selected Anchor Remodeling Landmark Pro for $16,800."},
            )
            assert r1.status_code == 200
            assert r1.json()["updated"] is True
            assert mock_refine.called

            r2 = client.post(
                f"/api/threads/{thread_id}/capture",
                data={"text": "We picked Option 2", "category": "home"},
                headers={"X-Family-User": "Alex"},
            )
            assert r2.status_code == 200
            body = r2.json()
            assert body["assistant_message"]["metadata"]["captures"][0]["document_id"] == str(doc_id)
            assert mock_cap.called


def test_migration_003_and_worker_retry_and_queue_route() -> None:
    from app.schemas import NoteIngestRequest
    from app.worker import fail_job, run_once

    root = Path(__file__).resolve().parents[1]
    sql_path = root / "migrations" / "003_pipes_queue_and_scoping.sql"
    rev_path = root / "alembic" / "versions" / "003_pipes_queue_and_scoping.py"
    assert sql_path.is_file()
    assert rev_path.is_file()
    sql = sql_path.read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS ingest_jobs" in sql
    assert "CREATE TABLE IF NOT EXISTS sync_cursors" in sql
    assert "ADD COLUMN IF NOT EXISTS visibility" in sql
    assert "idx_documents_external_unique" in sql

    note = NoteIngestRequest(
        text="Private dentist note",
        visibility="private",
        external_source="gmail",
        external_id="msg-123",
    )
    assert note.visibility == "private"
    assert note.external_source == "gmail"

    # Worker run_once happy path
    fake_job = {
        "id": uuid4(),
        "document_id": uuid4(),
        "job_type": "process_document",
        "attempts": 1,
        "max_attempts": 3,
        "priority": 1,
    }
    fake_res = MagicMock(title="Roof Quote", chunks_created=12, events_created=1)
    with (
        patch("app.worker.claim_next_job", return_value=fake_job),
        patch("app.worker.process_queued_document", return_value=fake_res) as mock_proc,
        patch("app.worker.complete_job") as mock_done,
    ):
        assert run_once("worker-test") is True
        mock_proc.assert_called_once_with(fake_job["document_id"])
        mock_done.assert_called_once_with(fake_job["id"])

    # Worker fail_job retries when attempts < max_attempts
    fake_conn = MagicMock()
    fake_cm = MagicMock()
    fake_cm.__enter__.return_value = fake_conn
    fake_cm.__exit__.return_value = None
    with (
        patch("app.worker.get_conn", return_value=fake_cm),
        patch("app.worker.update_document_progress") as mock_prog,
    ):
        fail_job(fake_job, RuntimeError("temporary network hiccup"))
        assert mock_prog.called
        assert mock_prog.call_args.args[1] == "retrying"

    # Queue status & activity endpoints scoped by current_user
    with (
        patch("app.main.init_pool"),
        patch("app.main.close_pool"),
        patch(
            "app.routers.documents.get_queue_status",
            return_value={"queued": 2, "running": 1, "completed": 10, "failed": 0, "dead": 0},
        ) as mock_qs,
        patch(
            "app.routers.documents.get_queue_activity",
            return_value={"active": [{"id": str(uuid4()), "title": "Proposal.pdf", "status": "processing"}], "recent": []},
        ) as mock_qa,
    ):
        with TestClient(app) as client:
            resp = client.get("/api/queue/status", headers={"X-Family-User": "sam"})
            assert resp.status_code == 200
            assert resp.json()["queued"] == 2
            assert resp.json()["running"] == 1
            assert mock_qs.call_args.kwargs["current_user"] == "Sam"

            act = client.get("/api/queue/activity", headers={"X-Family-User": "sam"})
            assert act.status_code == 200
            assert len(act.json()["active"]) == 1
            assert mock_qa.call_args.kwargs["current_user"] == "Sam"


def test_strict_proxy_auth_rejects_spoofed_header_and_exposes_auth_mode() -> None:
    from app.config import Settings

    strict_settings = Settings(
        auth_require_proxy_header=True,
        auth_logout_url="https://auth.example.com/logout",
    )
    with (
        patch("app.main.init_pool"),
        patch("app.main.close_pool"),
        patch("app.auth.get_settings", return_value=strict_settings),
        patch("app.routers.events.get_settings", return_value=strict_settings),
    ):
        with TestClient(app) as client:
            # Spoofed X-Family-User without trusted Remote-User -> 401
            denied = client.get("/api/config", headers={"X-Family-User": "Alex"})
            assert denied.status_code == 401

            # Trusted Remote-User from Authelia ForwardAuth -> 200 + auth_mode='proxy'
            allowed = client.get(
                "/api/config",
                headers={"Remote-User": "sam", "X-Family-User": "Alex"},
            )
            assert allowed.status_code == 200
            body = allowed.json()
            assert body["current_user"] == "Sam"
            assert body["auth_mode"] == "proxy"
            assert body["logout_url"] == "https://auth.example.com/logout"
