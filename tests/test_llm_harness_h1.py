"""Unit tests for Phase H1 (Agent Harness speed, prompt caching, ACI) & unified LLM transport."""

from __future__ import annotations

import json
import threading
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from app.llm import (
    LLMClient,
    _build_chat_system_prompt,
    _compact_tool_payload,
    _execute_tool_calls_batch,
    _is_read_only_tool,
    _sort_tools_deterministically,
)
from app.llm_router import (
    LLMRouter,
    clear_openai_client_cache,
    execute_openai_completion,
    get_openai_client,
)
from app.services.pii_shield import PIITokenMap


def test_openai_client_pool_reuses_clients_by_config():
    clear_openai_client_cache()
    c1 = get_openai_client("https://example.invalid/v1", "k1", timeout=60.0)
    c2 = get_openai_client("https://example.invalid/v1", "k1", timeout=60.0)
    c3 = get_openai_client("https://example.invalid/v1", "k2", timeout=60.0)
    assert c1 is c2
    assert c1 is not c3
    clear_openai_client_cache()


def test_execute_openai_completion_shared_pii_json_rehydration_and_metrics():
    fake_client = MagicMock()
    fake_client.base_url = "https://api.openai.com/v1"

    def fake_create(**kwargs):
        # Verify raw address was masked before outbound call
        sent = json.dumps(kwargs["messages"])
        assert "742 Evergreen Terrace" not in sent
        assert "[ADDR_1]" in sent
        return SimpleNamespace(
            model="gpt-4o-mini",
            usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5),
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(content='{"address": "[ADDR_1]", "ok": true}')
                )
            ],
        )

    fake_client.chat.completions.create.side_effect = fake_create
    tmap = PIITokenMap()
    with patch("app.llm_router.record_llm_call") as mock_metric:
        resp = execute_openai_completion(
            fake_client,
            operation="test_json",
            token_map=tmap,
            model="gpt-4o-mini",
            response_format={"type": "json_object"},
            messages=[{"role": "user", "content": "Home address is 742 Evergreen Terrace"}],
        )
    parsed = json.loads(resp.choices[0].message.content)
    assert parsed["address"] == "742 Evergreen Terrace"
    assert parsed["ok"] is True
    assert mock_metric.called
    assert mock_metric.call_args.kwargs["status"] == "ok"


def test_prompt_cache_prefix_layout_and_deterministic_tool_order():
    p1 = _build_chat_system_prompt(
        allow_capture=True,
        people_roster=[
            {"canonical_name": "Sam", "entity_type": "person"},
            {"canonical_name": "Alex", "entity_type": "person"},
        ],
        ref_date="2026-12-27",
        current_user="Alex",
        tuning=None,
        extra_system_prompt="Connected Google: alex@example.com",
    )
    p2 = _build_chat_system_prompt(
        allow_capture=True,
        people_roster=[
            {"canonical_name": "Alex", "entity_type": "person"},
            {"canonical_name": "Sam", "entity_type": "person"},
        ],
        ref_date="2026-12-28",
        current_user="Sam",
        tuning=None,
        extra_system_prompt="Connected Google: sam@example.com",
    )
    # Static prefix up to "Today's date:" must be byte-identical across users/days for KV caching
    prefix1 = p1.split("Today's date:")[0]
    prefix2 = p2.split("Today's date:")[0]
    assert prefix1 == prefix2
    # Dynamic date & connector context must appear at the tail, after static instructions
    assert p1.index("Today's date:") > 200
    assert p1.index("Connected Google:") > p1.index("Today's date:")

    tools_a = [
        {"type": "function", "function": {"name": "zeta"}},
        {"type": "function", "function": {"name": "alpha"}},
        {"type": "function", "function": {"name": "alpha"}},
    ]
    tools_b = [
        {"type": "function", "function": {"name": "alpha"}},
        {"type": "function", "function": {"name": "zeta"}},
    ]
    sorted_a = _sort_tools_deterministically(tools_a)
    sorted_b = _sort_tools_deterministically(tools_b)
    assert [t["function"]["name"] for t in sorted_a] == ["alpha", "zeta"]
    assert [t["function"]["name"] for t in sorted_b] == ["alpha", "zeta"]


def test_parallel_read_only_tools_and_sequential_mutating_tools():
    assert _is_read_only_tool("hybrid_search") is True
    assert _is_read_only_tool("query_events") is True
    assert _is_read_only_tool("connector__google__get_calendar_events") is True
    assert _is_read_only_tool("save_note") is False
    assert _is_read_only_tool("connector__google__create_calendar_event") is False

    # Prove 2 read-only tools truly execute concurrently using a 2-party Barrier
    barrier = threading.Barrier(2, timeout=3.0)

    def concurrent_exec(name: str, args: dict):
        barrier.wait()
        return {"tool": name, "q": args.get("query")}

    batch = [
        ("c1", "hybrid_search", {"query": "roof"}),
        ("c2", "query_events", {"query": "roof"}),
    ]
    results = _execute_tool_calls_batch(batch, concurrent_exec, PIITokenMap())
    # Exact input ordering preserved
    assert [r[0] for r in results] == ["c1", "c2"]
    assert results[0][3] == {"tool": "hybrid_search", "q": "roof"}
    assert results[1][3] == {"tool": "query_events", "q": "roof"}

    # Prove a batch with a mutating tool executes strictly sequentially in order
    order: list[str] = []

    def seq_exec(name: str, _args: dict):
        order.append(f"start:{name}")
        order.append(f"end:{name}")
        return {"ok": True}

    mixed_batch = [
        ("c1", "hybrid_search", {"query": "note"}),
        ("c2", "save_note", {"text": "hello"}),
    ]
    _execute_tool_calls_batch(mixed_batch, seq_exec, PIITokenMap())
    assert order == ["start:hybrid_search", "end:hybrid_search", "start:save_note", "end:save_note"]


def test_compact_tool_payload_and_aci_error_hints():
    big_list = [{"id": i, "content": "x" * 2000} for i in range(10)]
    compacted = json.loads(_compact_tool_payload(big_list, max_chars=4500))
    assert compacted["truncated"] is True
    assert compacted["total_count"] == 10
    assert 1 <= compacted["shown_count"] < 10
    assert "hint" in compacted

    from app.services.chat import _build_tool_executor

    with (
        patch("app.services.chat.get_document_by_id", return_value=None),
        patch("app.services.chat.update_task", return_value=None),
        patch("app.services.chat.list_tasks", return_value=[{"id": "t-1", "title": "Buy milk", "status": "open"}]),
    ):
        executor = _build_tool_executor("test", {}, current_user="Alex", allow_capture=True)
        doc_err = executor("get_document", {"document_id": "missing-id"})
        assert "hint" in doc_err
        task_err = executor("update_task", {"task_id": "bad-id", "status": "done"})
        assert "hint" in task_err
        assert task_err["available_tasks"][0]["id"] == "t-1"
        unknown_err = executor("does_not_exist", {})
        assert "hint" in unknown_err
