"""Unit tests for supersede_document chat tool wiring, include_superseded forwarding, and S4 governance."""

from __future__ import annotations

from unittest.mock import patch
from uuid import uuid4

from app.llm import CAPTURE_TOOLS, RAG_TOOLS, READ_ONLY_TOOLS, TOOL_STATUS_LABELS
from app.security_policies import AgentPolicyEngine, DB_MUTATING_TOOLS, TurnTrace
from app.services.chat import _build_tool_executor


def test_tool_schemas_expose_include_superseded_and_supersede_document():
    rag_by_name = {t["function"]["name"]: t["function"]["parameters"]["properties"] for t in RAG_TOOLS}
    assert "include_superseded" in rag_by_name["hybrid_search"]
    assert "include_superseded" in rag_by_name["query_events"]

    cap_by_name = {t["function"]["name"]: t["function"]["parameters"]["properties"] for t in CAPTURE_TOOLS}
    assert "supersede_document" in cap_by_name
    assert {"new_document_id", "old_document_id", "undo", "force"}.issubset(cap_by_name["supersede_document"].keys())
    assert "supersede_document" in TOOL_STATUS_LABELS
    assert "supersede_document" in DB_MUTATING_TOOLS
    assert "supersede_document" not in READ_ONLY_TOOLS


def test_chat_search_and_events_forward_include_superseded_flag():
    executor = _build_tool_executor(
        "compare our old and new roofing quotes",
        {},
        current_user="Alex",
        user_circles=["household"],
        allow_capture=True,
    )

    with (
        patch("app.services.chat.hybrid_search", return_value=[]) as mock_search,
        patch("app.services.chat.query_events", return_value=[]) as mock_events,
    ):
        executor("hybrid_search", {"query": "roofing quotes"})
        assert mock_search.call_args.kwargs["include_superseded"] is False

        executor("hybrid_search", {"query": "roofing quotes", "include_superseded": True})
        assert mock_search.call_args.kwargs["include_superseded"] is True

        executor("query_events", {"query": "insurance payment", "include_superseded": True})
        assert mock_events.call_args.kwargs["include_superseded"] is True


def test_chat_supersede_document_tool_links_undoes_and_handles_guard_errors():
    old_id = uuid4()
    new_id = uuid4()
    engine = AgentPolicyEngine(TurnTrace(user="Alex", thread_id="t-1", default_visibility="household"))
    executor = _build_tool_executor(
        "mark the new policy as replacing the old one",
        {},
        current_user="Alex",
        user_circles=["household"],
        allow_capture=True,
        policy_engine=engine,
    )

    # 1. Successful link
    with patch(
        "app.services.chat.supersede_document",
        return_value={
            "ok": True,
            "document_id": str(new_id),
            "supersedes_document_id": str(old_id),
            "superseded_title": "2025 Auto Policy",
            "active_now": True,
        },
    ) as mock_sup:
        res = executor(
            "supersede_document",
            {"new_document_id": str(new_id), "old_document_id": str(old_id)},
        )
    assert res["superseded"] is True
    assert res["superseded_title"] == "2025 Auto Policy"
    assert mock_sup.call_args.args == (new_id, old_id)
    assert engine.trace.db_mutations_count == 1

    # 2. Guard violation returns structured ACI error + hint
    with patch(
        "app.services.chat.supersede_document",
        side_effect=ValueError("A narrower-visibility document cannot supersede a broader shared document."),
    ):
        err = executor(
            "supersede_document",
            {"new_document_id": str(new_id), "old_document_id": str(old_id)},
        )
    assert "narrower-visibility" in err["error"]
    assert "hint" in err

    # 3. Undo restores the previously archived record
    with patch(
        "app.services.chat.clear_document_supersede",
        return_value={
            "ok": True,
            "document_id": str(new_id),
            "cleared_supersedes_document_id": str(old_id),
        },
    ) as mock_clear:
        restored = executor(
            "supersede_document",
            {"new_document_id": str(new_id), "undo": True},
        )
    assert restored["restored"] is True
    assert restored["cleared_supersedes_document_id"] == str(old_id)
    assert mock_clear.call_args.args == (new_id,)
