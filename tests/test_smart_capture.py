"""Unit tests for non-blocking async Smart Capture queue & worker job."""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from unittest.mock import MagicMock, patch
from uuid import uuid4

from app.services.input_classifier import ClassificationResult
from app.services.smart_capture import enqueue_smart_capture, process_smart_capture


def test_enqueue_smart_capture_stages_files_and_queues_job(tmp_path: Path):
    f1 = tmp_path / "lidl1.jpg"
    f1.write_bytes(b"\xff\xd8\xff\xe0img1")

    mock_storage = MagicMock()
    mock_storage.enabled = True
    mock_storage.upload_file_path.return_value = ("family-docs", "dev/uploads/abc_lidl1.jpg")

    tid = uuid4()
    asst_id = uuid4()
    tracking_id = uuid4()
    user_id = uuid4()

    @contextmanager
    def fake_conn():
        conn = MagicMock()
        user_row = {
            "id": user_id,
            "thread_id": tid,
            "role": "user",
            "content": "Attached lidl1.jpg",
            "sources": [],
            "tool_calls": [],
            "metadata": {},
            "created_at": "2026-12-18T00:00:00Z",
        }
        asst_row = {
            "id": asst_id,
            "thread_id": tid,
            "role": "assistant",
            "content": "Queued lidl1.jpg",
            "sources": [],
            "tool_calls": ["smart_capture"],
            "metadata": {"smart_capture_status": "queued"},
            "created_at": "2026-12-18T00:00:00Z",
        }
        doc_row = {"id": tracking_id}
        thread_row = {
            "id": tid,
            "owner_user": "Alex",
            "title": "Upload: lidl1.jpg",
            "tuning_context": {},
            "is_shared": False,
            "archived": False,
            "created_at": "2026-12-18T00:00:00Z",
            "updated_at": "2026-12-18T00:00:00Z",
        }
        cnt_row = {"cnt": 2}
        conn.execute.return_value.fetchone.side_effect = [user_row, asst_row, doc_row, thread_row, cnt_row]
        yield conn

    with (
        patch("app.services.smart_capture.get_storage", return_value=mock_storage),
        patch("app.services.smart_capture.get_conn", fake_conn),
        patch("app.services.smart_capture.enqueue_ingest_job") as mock_enq,
    ):
        res = enqueue_smart_capture(
            thread_id=tid,
            thread_title="New Chat",
            owner_user="Alex",
            user_circles=["household"],
            effective_attachments=[
                {"file_path": f1, "filename": "lidl1.jpg", "content_type": "image/jpeg"}
            ],
        )

    assert mock_storage.upload_file_path.call_count == 1
    assert mock_enq.called
    assert mock_enq.call_args.kwargs["job_type"] == "smart_capture"
    assert res["assistant_message"]["metadata"]["smart_capture_status"] == "queued"


def test_process_smart_capture_routes_circular_and_updates_chat_message(tmp_path: Path):
    tracking_id = uuid4()
    asst_id = str(uuid4())
    tid = str(uuid4())

    doc_row = {
        "id": tracking_id,
        "title": "Upload: lidl1.jpg",
        "metadata": {
            "smart_capture": {
                "batch_id": "batch123",
                "thread_id": tid,
                "assistant_message_id": asst_id,
                "owner_user": "Alex",
                "user_circles": ["household"],
                "explicit_domain": "household",
                "visibility": "household",
                "text": "",
                "staged_files": [
                    {
                        "filename": "lidl1.jpg",
                        "content_type": "image/jpeg",
                        "bucket": "family-docs",
                        "s3_key": "dev/uploads/lidl1.jpg",
                    }
                ],
            }
        },
    }

    @contextmanager
    def fake_conn():
        conn = MagicMock()
        conn.execute.return_value.fetchone.return_value = doc_row
        yield conn

    mock_storage = MagicMock()
    mock_storage.download_to_path.side_effect = lambda b, k, dest: Path(dest).write_bytes(b"\xff\xd8\xff")

    fake_circular = {
        "store": "Lidl",
        "valid_until": "2026-12-25",
        "all_expired": False,
        "imported_count": 12,
        "deals": [{"item_name": "Butter", "sale_price": "$2.99"}],
        "matches": [],
    }

    with (
        patch("app.services.smart_capture.get_conn", fake_conn),
        patch("app.services.smart_capture.get_storage", return_value=mock_storage),
        patch("app.services.smart_capture.update_document_progress"),
        patch(
            "app.services.capture_router.classify_capture_input",
            return_value=ClassificationResult(domain="kitchen_deals", confidence=0.95, method="llm"),
        ),
        patch("app.services.kitchen_deals.ingest_circular_deals", return_value=fake_circular),
        patch("app.services.smart_capture._update_chat_assistant_message") as mock_upd,
    ):
        res = process_smart_capture(tracking_id)

    assert res.status == "processed"
    assert "Lidl" in res.title
    assert mock_upd.called
    assert "12 deals" in mock_upd.call_args.kwargs["content"]
    assert "/kitchen?tab=deals" in mock_upd.call_args.kwargs["content"]


def test_enqueue_smart_capture_respects_documents_check_constraints(tmp_path: Path):
    valid_source_types = {"note", "pdf", "photo", "email", "audio", "other"}
    valid_statuses = {"pending", "queued", "processing", "processed", "failed"}

    cases = [
        ("flyer.pdf", "application/pdf", b"%PDF-1.4", "pdf"),
        ("circular.jpg", "image/jpeg", b"\xff\xd8\xff", "photo"),
        ("clip.mp3", "audio/mpeg", b"ID3", "audio"),
        ("notes.bin", "application/octet-stream", b"abc", "other"),
    ]

    for fname, ctype, payload, expected_st in cases:
        fpath = tmp_path / fname
        fpath.write_bytes(payload)
        recorded_inserts: list[tuple[str, tuple]] = []

        mock_storage = MagicMock()
        mock_storage.enabled = True
        mock_storage.upload_file_path.return_value = ("family-docs", f"dev/uploads/{fname}")

        tid = uuid4()
        uid = uuid4()
        aid = uuid4()
        did = uuid4()

        @contextmanager
        def fake_conn():
            conn = MagicMock()

            def _exec(sql, params=None):
                if "INSERT INTO documents" in sql:
                    recorded_inserts.append((sql, params))
                cur = MagicMock()
                if "INSERT INTO chat_messages" in sql and "'user'" in sql:
                    cur.fetchone.return_value = {"id": uid, "thread_id": tid, "role": "user", "content": "", "sources": [], "tool_calls": [], "metadata": {}, "created_at": "2026-12-19T00:00:00Z"}
                elif "INSERT INTO chat_messages" in sql:
                    cur.fetchone.return_value = {"id": aid, "thread_id": tid, "role": "assistant", "content": "", "sources": [], "tool_calls": [], "metadata": {"smart_capture_status": "queued"}, "created_at": "2026-12-19T00:00:00Z"}
                elif "INSERT INTO documents" in sql:
                    cur.fetchone.return_value = {"id": did}
                elif "UPDATE chat_threads" in sql:
                    cur.fetchone.return_value = {"id": tid, "owner_user": "Alex", "title": fname, "tuning_context": {}, "is_shared": False, "archived": False, "created_at": "2026-12-19T00:00:00Z", "updated_at": "2026-12-19T00:00:00Z"}
                else:
                    cur.fetchone.return_value = {"cnt": 2}
                return cur

            conn.execute.side_effect = _exec
            yield conn

        with (
            patch("app.services.smart_capture.get_storage", return_value=mock_storage),
            patch("app.services.smart_capture.get_conn", fake_conn),
            patch("app.services.smart_capture.enqueue_ingest_job"),
        ):
            enqueue_smart_capture(
                thread_id=tid,
                thread_title="New Chat",
                owner_user="Alex",
                user_circles=["household"],
                effective_attachments=[{"file_path": fpath, "filename": fname, "content_type": ctype}],
            )

        assert len(recorded_inserts) == 1
        sql, params = recorded_inserts[0]
        assert params[0] == expected_st
        assert params[0] in valid_source_types
        assert "'queued'" in sql

    # Also ensure smart_capture.py never writes invalid document statuses like 'ready'
    src = (Path(__file__).resolve().parents[1] / "app" / "services" / "smart_capture.py").read_text(encoding="utf-8")
    import re
    for st in re.findall(r"status\s*=\s*'([a-z_]+)'", src):
        assert st in valid_statuses, f"Invalid documents.status literal '{st}' in smart_capture.py"


def test_retry_failed_document_preserves_smart_capture_job_type():
    from app.services.ingest import retry_failed_document

    doc_id = uuid4()
    inserted_jobs: list[tuple] = []

    @contextmanager
    def fake_conn():
        conn = MagicMock()

        def _exec(sql, params=None):
            cur = MagicMock()
            if "UPDATE documents" in sql:
                cur.fetchone.return_value = {
                    "id": doc_id,
                    "title": "Upload: flyer.pdf",
                    "status": "queued",
                    "progress_stage": "queued",
                    "progress_detail": {},
                    "metadata": {"smart_capture": {"batch_id": "abc123", "staged_files": []}},
                }
            elif "INSERT INTO ingest_jobs" in sql:
                inserted_jobs.append(params)
            return cur

        conn.execute.side_effect = _exec
        yield conn

    with patch("app.services.ingest.get_conn", fake_conn):
        res = retry_failed_document(doc_id, current_user="Alex", user_circles=["household"])

    assert res is not None
    assert len(inserted_jobs) == 1
    assert inserted_jobs[0][1] == "smart_capture"


def test_resolve_domain_visibility_enforces_domain_access_policies():
    from app.services.household import DEFAULT_DOMAIN_POLICIES, resolve_domain_visibility

    with patch(
        "app.services.household.get_household_config",
        return_value={"domain_policies": DEFAULT_DOMAIN_POLICIES},
    ):
        # Private records are never broadened
        assert resolve_domain_visibility("kitchen", "private") == "private"
        assert resolve_domain_visibility("finance", "private") == "private"
        # Finance clamps a household-scoped shared inbox capture down to 'parents'
        assert resolve_domain_visibility("finance", "household") == "parents"
        assert resolve_domain_visibility("finance", "parents") == "parents"
        # Kitchen deals inherits kitchen policy
        assert resolve_domain_visibility("kitchen_deals", "household") == "household"


def test_route_headless_capture_routes_circular_deals_recipes_and_clamps_domain_policy(tmp_path: Path):
    from app.services.input_classifier import ClassificationResult
    from app.services.smart_capture import route_headless_capture

    # 1. Store circular email -> routes to kitchen_deals (auto-expiring + match alerts) without ingesting into household
    circular_pdf = tmp_path / "safeway-weekly-ad.pdf"
    circular_pdf.write_bytes(b"%PDF-1.4 fake weekly circular")
    fake_circular = {
        "store": "Safeway",
        "imported_count": 9,
        "valid_until": "2027-01-03",
        "matches": [{"item_name": "Strawberries", "sale_price": "$2.99", "matched_reasons": ["On Groceries"]}],
    }
    mock_note = MagicMock()
    mock_file = MagicMock()
    with (
        patch("app.services.kitchen_deals.ingest_circular_deals", return_value=fake_circular) as mock_deals,
        patch("app.services.kitchen_deals._record_headless_deals_receipt", return_value="receipt-doc-1"),
    ):
        res_deals = route_headless_capture(
            owner_user="Brett",
            visibility="household",
            user_circles=["household", "parents"],
            title="Email: Safeway Weekly Ad — Dec 27",
            text="Check out this week's Safeway weekly ad grocery deals!",
            attachments=[
                {
                    "file_path": circular_pdf,
                    "filename": "safeway-weekly-ad.pdf",
                    "content_type": "application/pdf",
                }
            ],
            external_source="gmail",
            external_id="gmail:m_circ",
            note_ingester=mock_note,
            file_ingester=mock_file,
        )

    assert res_deals["ok"] is True
    assert res_deals["domain"] == "kitchen_deals"
    assert res_deals["deals_imported"] == 9
    assert res_deals["document_id"] == "receipt-doc-1"
    assert mock_deals.called
    assert mock_deals.call_args.kwargs["notify_matches"] is True
    assert not mock_note.called
    assert not mock_file.called
    assert not circular_pdf.exists()  # temp file cleaned up

    # 2. Recipe email text -> routes into isolated `kitchen` Recipes Vault with category='recipe'
    recipe_calls = []

    def capture_note(req):
        recipe_calls.append(req)
        return MagicMock(document_id="recipe-doc-1")

    with patch(
        "app.services.capture_router.classify_capture_input",
        return_value=ClassificationResult(domain="kitchen", confidence=0.92, method="llm", reason="Recipe email"),
    ):
        res_recipe = route_headless_capture(
            owner_user="Brett",
            visibility="household",
            title="Email: Mom's Chili Recipe",
            text="Ingredients: 2 lbs ground beef, 2 cans kidney beans, 1 can crushed tomatoes, chili powder... Directions: brown beef...",
            external_source="gmail",
            external_id="gmail:m_rec",
            note_ingester=capture_note,
        )

    assert res_recipe["domain"] == "kitchen"
    assert recipe_calls[0].domain == "kitchen"
    assert recipe_calls[0].category == "recipe"

    # 3. Future `finance` intent arriving on household inbox -> automatically clamped to `parents`
    fin_calls = []

    def capture_fin(req):
        fin_calls.append(req)
        return MagicMock(document_id="fin-doc-1")

    with (
        patch(
            "app.services.capture_router.classify_capture_input",
            return_value=ClassificationResult(domain="finance", confidence=0.95, method="llm", reason="Bank statement"),
        ),
        patch(
            "app.services.household.get_household_config",
            return_value={
                "domain_policies": {
                    "finance": {"default_visibility": "parents", "allowed_circles": ["parents"]},
                }
            },
        ),
    ):
        res_fin = route_headless_capture(
            owner_user="Brett",
            visibility="household",
            title="Email: Monthly Brokerage Statement",
            text="Your monthly portfolio statement is ready for review with full balances and allocations...",
            external_source="gmail",
            external_id="gmail:m_fin",
            note_ingester=capture_fin,
        )

    assert res_fin["domain"] == "finance"
    assert res_fin["visibility"] == "parents"
    assert fin_calls[0].domain == "finance"
    assert fin_calls[0].visibility == "parents"


def test_custom_capture_domain_plugin_registers_classifier_and_handler_with_zero_core_edits():
    import re
    from app.registries import CaptureContext, CaptureDomainSpec, CaptureOutcome, capture_domain_registry
    from app.services.input_classifier import classify_capture_input
    from app.services.smart_capture import route_headless_capture

    handled: list[CaptureContext] = []

    def fake_warranty_handler(ctx: CaptureContext) -> CaptureOutcome:
        handled.append(ctx)
        return CaptureOutcome(
            domain=ctx.domain,
            visibility=ctx.visibility,
            document_id="warranty-doc-99",
            title="Warranty Registered",
            extra={"warranty_registered": True},
        )

    spec = CaptureDomainSpec(
        domain="warranties_custom",
        label="Product Warranties",
        description="Extended warranty certificates and registration confirmations.",
        policy_domain="household",
        keyword_pattern=re.compile(r"\bextended\s+warranty\s+certificate\b", re.IGNORECASE),
        keyword_reason="Matched warranty certificate keyword",
        classifier_rules=("Extended warranty registration certificates -> `warranties_custom`.",),
        handler=fake_warranty_handler,
    )
    capture_domain_registry.register(spec)
    try:
        from app.services.input_classifier import _build_classifier_system_prompt

        prompt = _build_classifier_system_prompt()
        assert "Extended warranty registration certificates -> `warranties_custom`." in prompt

        cls = classify_capture_input(title="Extended Warranty Certificate — Bosch Dishwasher")
        assert cls.domain == "warranties_custom"
        assert cls.method == "keyword"

        res = route_headless_capture(
            owner_user="Brett",
            visibility="household",
            title="Extended Warranty Certificate — Bosch Dishwasher",
            text="Your 5-year extended warranty certificate is active.",
            external_source="gmail",
            external_id="gmail:m_warr",
        )
        assert res["ok"] is True
        assert res["domain"] == "warranties_custom"
        assert res["document_id"] == "warranty-doc-99"
        assert res["warranty_registered"] is True
        assert len(handled) == 1
    finally:
        capture_domain_registry.unregister("warranties_custom")


def test_dispatch_capture_cleans_up_temp_files_even_when_handler_raises(tmp_path: Path):
    import pytest
    from app.registries import CaptureDomainSpec, capture_domain_registry
    from app.services.capture_router import dispatch_capture

    temp_pdf = tmp_path / "leaky-upload.pdf"
    temp_pdf.write_bytes(b"%PDF-1.4 payload")

    def boom_handler(_ctx):
        raise RuntimeError("simulated domain handler failure")

    capture_domain_registry.register(
        CaptureDomainSpec(
            domain="boom_domain",
            label="Boom",
            description="Test failing handler",
            handler=boom_handler,
        )
    )
    try:
        with pytest.raises(RuntimeError, match="simulated domain handler failure"):
            dispatch_capture(
                owner_user="Brett",
                explicit_domain="boom_domain",
                attachments=[{"file_path": temp_pdf, "filename": temp_pdf.name, "content_type": "application/pdf"}],
                cleanup_attachments=True,
            )
        assert not temp_pdf.exists()
    finally:
        capture_domain_registry.unregister("boom_domain")


def test_enqueue_headless_smart_capture_and_process_updates_suggestion_without_chat_messages(tmp_path: Path):
    from app.services.capture_router import CaptureOutcome
    from app.services.smart_capture import enqueue_headless_smart_capture, process_smart_capture

    pdf = tmp_path / "costco-flyer.pdf"
    pdf.write_bytes(b"%PDF-1.4 costco deals")
    tracking_id = uuid4()
    suggestion_id = uuid4()
    final_doc_id = uuid4()
    executed_sql: list[str] = []

    mock_storage = MagicMock()
    mock_storage.enabled = True
    mock_storage.upload_file_path.return_value = ("family-docs", "dev/uploads/costco-flyer.pdf")
    mock_storage.download_to_path.side_effect = lambda b, k, dest: Path(dest).write_bytes(b"%PDF-1.4 costco deals")

    stored_payload: dict = {}

    @contextmanager
    def fake_conn():
        conn = MagicMock()

        def _exec(sql, params=None):
            executed_sql.append(sql)
            cur = MagicMock()
            if "INSERT INTO documents" in sql:
                import json as _json

                stored_payload.update(_json.loads(params[-1])["smart_capture"])
                cur.fetchone.return_value = {"id": tracking_id}
            elif "SELECT id, title, metadata FROM documents" in sql:
                cur.fetchone.return_value = {
                    "id": tracking_id,
                    "title": "Email: Costco Deals",
                    "metadata": {"smart_capture": stored_payload},
                }
            return cur

        conn.execute.side_effect = _exec
        yield conn

    fake_outcome = CaptureOutcome(
        domain="kitchen_deals",
        visibility="household",
        document_id=str(final_doc_id),
        title="Costco Circular (14 deals)",
        summary="Extracted 14 deals from Costco",
        category="kitchen_deals",
    )

    with (
        patch("app.services.smart_capture.get_storage", return_value=mock_storage),
        patch("app.services.smart_capture.get_conn", fake_conn),
        patch("app.services.smart_capture.enqueue_ingest_job") as mock_enq,
        patch("app.services.smart_capture.update_document_progress"),
        patch("app.services.smart_capture.dispatch_capture", return_value=fake_outcome) as mock_dispatch,
        patch("app.services.smart_capture._update_chat_assistant_message") as mock_chat_upd,
    ):
        enq_res = enqueue_headless_smart_capture(
            owner_user="Brett",
            visibility="household",
            title="Email: Costco Deals",
            text="Costco coupon book attached",
            attachments=[{"file_path": pdf, "filename": pdf.name, "content_type": "application/pdf"}],
            external_source="gmail",
            external_id="gmail:m_costco",
            suggestion_id=str(suggestion_id),
        )
        assert enq_res["ok"] is True
        assert enq_res["queued"] is True
        assert enq_res["document_id"] == str(tracking_id)
        assert mock_enq.called
        assert not any("chat_messages" in s for s in executed_sql)

        proc_res = process_smart_capture(tracking_id)

    assert proc_res.status == "processed"
    assert mock_dispatch.called
    assert not mock_chat_upd.called
    assert any("UPDATE gmail_sync_suggestions" in s for s in executed_sql)


def test_kitchen_recipe_capture_plugin_extracts_structured_metadata_from_pdf(tmp_path: Path):
    from app.registries import capture_domain_registry
    from app.services.bootstrap import bootstrap_domain_plugins
    from app.services.capture_router import dispatch_capture
    from app.services.input_classifier import ClassificationResult

    bootstrap_domain_plugins()
    assert capture_domain_registry.get("kitchen") is not None
    assert capture_domain_registry._handlers.get("kitchen") is not None
    assert capture_domain_registry._handlers.get("kitchen_deals") is not None

    pdf = tmp_path / "scan_4092.pdf"
    pdf.write_bytes(b"%PDF-1.4 fake recipe pdf")
    recipe_doc_id = uuid4()
    saved_calls: list[dict] = []

    def fake_ingest_content(**kwargs):
        saved_calls.append(kwargs)
        return MagicMock(
            document_id=recipe_doc_id,
            title=kwargs["title"],
            summary="Lemon herb roasted chicken",
            category="recipe",
            domain="kitchen",
            status="processed",
            deduplicated=False,
            chunks_created=1,
            events_created=0,
        )

    fake_llm = MagicMock()
    fake_llm.enabled = True
    fake_llm.extract_recipe_structured.return_value = {
        "title": "QA Lemon Herb Roasted Chicken",
        "description": "Crispy roasted chicken thighs with lemon and rosemary.",
        "prep_time": "15 minutes",
        "cook_time": "45 minutes",
        "servings": "4",
        "ingredients": ["4 chicken thighs", "2 lemons", "3 tbsp olive oil", "4 cloves garlic"],
        "instructions": ["Preheat oven to 425 F.", "Roast chicken for 45 minutes."],
        "tags": ["chicken", "dinner"],
    }

    fake_storage = MagicMock()
    fake_storage.enabled = True
    fake_storage.upload_file_path.return_value = ("family-docs", "dev/recipes/scan_4092.pdf")

    with (
        patch(
            "app.services.capture_router.classify_capture_input",
            return_value=ClassificationResult(domain="kitchen", confidence=0.99, method="llm"),
        ),
        patch(
            "app.services.kitchen_recipes._extract_file_from_path",
            return_value=("QA Lemon Herb Roasted Chicken\nIngredients:\n- 4 chicken thighs", False, 1),
        ),
        patch("app.services.kitchen_recipes.LLMClient", return_value=fake_llm),
        patch("app.services.kitchen_recipes.get_storage", return_value=fake_storage),
        patch("app.services.kitchen_recipes.ingest_content", side_effect=fake_ingest_content),
    ):
        outcome = dispatch_capture(
            owner_user="Brett",
            visibility="household",
            attachments=[{"file_path": pdf, "filename": "scan_4092.pdf", "content_type": "application/pdf"}],
            cleanup_attachments=True,
        )

    assert outcome.domain == "kitchen"
    assert outcome.title == "QA Lemon Herb Roasted Chicken"
    assert outcome.extra["ingredients_count"] == 4
    assert outcome.extra["structured_recipe"] is True
    assert f"/kitchen?tab=recipes&recipe={recipe_doc_id}" in outcome.chat_markdown
    assert not pdf.exists()

    assert len(saved_calls) == 1
    saved = saved_calls[0]
    assert saved["domain"] == "kitchen"
    assert saved["category"] == "recipe"
    assert saved["title"] == "QA Lemon Herb Roasted Chicken"
    assert saved["s3_key"] == "dev/recipes/scan_4092.pdf"
    assert saved["metadata"]["recipe"]["prep_time"] == "15 minutes"
    assert len(saved["metadata"]["recipe"]["ingredients"]) == 4
    assert len(saved["metadata"]["recipe"]["instructions"]) == 2



