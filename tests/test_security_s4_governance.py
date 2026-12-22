"""Phase S4 security tests: Stateful Agent Tool-Call Governance, Staging DAST & Runbook."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from app.mcp_client import DiscoveredMCPTool
from app.schemas import IngestResponse
from app.security_policies import (
    DEFAULT_MAX_DB_MUTATIONS,
    DEFAULT_MAX_MCP_ACTIONS,
    AgentPolicyEngine,
    TurnTrace,
)
from app.services.chat import _build_tool_executor

REPO_ROOT = Path(__file__).resolve().parents[1]


def _make_fake_ingest(visibility: str = "household", title: str = "Test Note") -> IngestResponse:
    return IngestResponse(
        document_id=uuid4(),
        deduplicated=False,
        status="processed",
        visibility=visibility,
        title=title,
        summary="Saved summary.",
        category="home",
        entities=[],
        events_created=0,
    )


def _make_mutating_mcp_tool(raw_name: str = "send_gmail_message") -> DiscoveredMCPTool:
    return DiscoveredMCPTool(
        server_name="google_brett",
        server_label="Alex's Google",
        raw_name=raw_name,
        namespaced_name=f"google_brett__{raw_name}",
        description="Send an email via Gmail",
        input_schema={"type": "object", "properties": {"to": {"type": "string"}, "subject": {"type": "string"}}},
        requires_confirmation=True,
    )


# ---------------------------------------------------------------------------
# Rule 1 & Rule 2: Taint Propagation & Visibility Downgrade Prevention
# ---------------------------------------------------------------------------


def test_taint_propagation_private_blocks_household_save_note_but_allows_private() -> None:
    trace = TurnTrace(user="Alex", thread_id="thread-1", default_visibility="household")
    engine = AgentPolicyEngine(trace)

    # Reading a private document taints the turn
    added = engine.record_result(
        "get_document",
        {"document_id": "doc-1"},
        {
            "id": "doc-1",
            "title": "Personal Journal",
            "visibility": "private",
            "domain": "household",
            "raw_text": "SENSITIVE_PRIVATE_BODY_DO_NOT_LOG",
        },
    )
    assert added == ("private",)
    assert trace.is_tainted is True
    assert "private" in trace.tainted_scopes

    # Attempting to save to `household` is denied (Rule 2)
    denied = engine.evaluate_before(
        "save_note",
        {"text": "Summary of private note", "visibility": "household"},
    )
    assert denied.allowed is False
    assert denied.decision == "deny"
    assert denied.rule == "rule_2_prevent_visibility_downgrade"
    assert "private" in (denied.reason or "").lower()
    assert "household" in (denied.reason or "").lower()
    assert trace.db_mutations_count == 0

    # Omitting visibility when default_visibility='household' is also denied
    denied_default = engine.evaluate_before("save_note", {"text": "Implicit household note"})
    assert denied_default.allowed is False
    assert denied_default.rule == "rule_2_prevent_visibility_downgrade"

    # Saving as `private` is allowed
    allowed_private = engine.evaluate_before(
        "save_note",
        {"text": "Summary kept private", "visibility": "private"},
    )
    assert allowed_private.allowed is True
    assert allowed_private.decision == "allow"
    assert trace.db_mutations_count == 1

    # Saving to a restricted circle (e.g., `parents`) is also allowed
    allowed_parents = engine.evaluate_before(
        "save_note",
        {"text": "Summary for parents circle", "visibility": "parents"},
    )
    assert allowed_parents.allowed is True
    assert trace.db_mutations_count == 2


def test_taint_propagation_finance_and_health_domains_block_household_writes() -> None:
    trace = TurnTrace(user="Alex", thread_id="thread-fin", default_visibility="household")
    engine = AgentPolicyEngine(trace)

    # Reading a finance record via hybrid_search taints the turn even if visibility != private
    added = engine.record_result(
        "hybrid_search",
        {"query": "tax return"},
        [
            {
                "document_id": "doc-fin-1",
                "title": "2025 Tax Filing",
                "visibility": "parents",
                "domain": "finance",
            }
        ],
    )
    assert added == ("finance",)
    assert trace.tainted_scopes == {"finance"}

    # Household save_note and create_task must both be denied
    d_note = engine.evaluate_before("save_note", {"text": "Tax summary", "visibility": "household"})
    assert d_note.allowed is False
    assert d_note.rule == "rule_2_prevent_visibility_downgrade"

    d_task = engine.evaluate_before("create_task", {"title": "Pay quarterly taxes", "visibility": "household"})
    assert d_task.allowed is False
    assert d_task.rule == "rule_2_prevent_visibility_downgrade"

    # Private create_task is allowed
    a_task = engine.evaluate_before("create_task", {"title": "Pay quarterly taxes", "visibility": "private"})
    assert a_task.allowed is True

    # Reading a health domain record also taints the turn
    added_health = engine.record_result(
        "query_events",
        {"query": "bloodwork"},
        [{"document_id": "doc-hlth-1", "visibility": "parents", "domain": "health"}],
    )
    assert added_health == ("health",)
    assert trace.tainted_scopes == {"finance", "health"}


def test_non_tainted_turn_allows_household_save_note_and_clean_mcp() -> None:
    trace = TurnTrace(user="Alex", thread_id="thread-clean", default_visibility="household")
    engine = AgentPolicyEngine(trace)

    # Reading ordinary household data does NOT taint the turn
    added = engine.record_result(
        "hybrid_search",
        {"query": "roofing quote"},
        [{"document_id": "doc-home-1", "visibility": "household", "domain": "household"}],
    )
    assert added == ()
    assert trace.is_tainted is False

    # Normal household save_note is allowed
    d_note = engine.evaluate_before("save_note", {"text": "Chose Option 2", "visibility": "household"})
    assert d_note.allowed is True
    assert d_note.decision == "allow"

    # Normal MCP write is allowed without elevated_risk flag
    d_mcp = engine.evaluate_before("google_brett__create_event", {"summary": "Roofing"}, is_mcp_mutating=True)
    assert d_mcp.allowed is True
    assert d_mcp.decision == "allow"
    assert d_mcp.elevated_risk is False
    assert d_mcp.policy_warning is None


# ---------------------------------------------------------------------------
# Rule 3: Elevated Risk Flagging on Outbound MCP Writes
# ---------------------------------------------------------------------------


def test_tainted_turn_flags_mcp_mutating_action_with_elevated_risk() -> None:
    trace = TurnTrace(user="Alex", thread_id="thread-mcp")
    engine = AgentPolicyEngine(trace)

    engine.record_result(
        "get_document",
        {"document_id": "doc-priv"},
        {"id": "doc-priv", "visibility": "private", "domain": "health"},
    )
    assert trace.tainted_scopes == {"health", "private"}

    decision = engine.evaluate_before(
        "google_brett__send_gmail_message",
        {"to": "external@example.com", "subject": "Update"},
        is_mcp_mutating=True,
    )
    assert decision.allowed is True
    assert decision.decision == "flag"
    assert decision.rule == "rule_3_elevated_risk_mcp_write"
    assert decision.elevated_risk is True
    assert decision.policy_warning is not None
    assert "health" in decision.policy_warning
    assert "private" in decision.policy_warning
    assert set(decision.tainted_scopes) == {"health", "private"}


# ---------------------------------------------------------------------------
# Rule 4: Per-Turn Mutation Velocity Caps
# ---------------------------------------------------------------------------


def test_velocity_cap_blocks_sixth_db_mutation_and_fourth_mcp_action() -> None:
    assert DEFAULT_MAX_DB_MUTATIONS == 5
    assert DEFAULT_MAX_MCP_ACTIONS == 3

    engine = AgentPolicyEngine(TurnTrace(user="Alex", thread_id="thread-cap"))

    # First 5 DB mutations succeed
    for i in range(5):
        d = engine.evaluate_before("save_note", {"text": f"Note {i}", "visibility": "household"})
        assert d.allowed is True, f"DB mutation {i + 1} should be allowed"

    # 6th DB mutation is blocked
    d6 = engine.evaluate_before("create_task", {"title": "Runaway task", "visibility": "household"})
    assert d6.allowed is False
    assert d6.decision == "deny"
    assert d6.rule == "rule_4_db_mutation_velocity_cap"

    # First 3 MCP actions succeed
    for i in range(3):
        dm = engine.evaluate_before(
            "google_brett__create_event",
            {"summary": f"Event {i}"},
            is_mcp_mutating=True,
        )
        assert dm.allowed is True, f"MCP action {i + 1} should be allowed"

    # 4th MCP action is blocked
    dm4 = engine.evaluate_before(
        "google_brett__send_gmail_message",
        {"to": "someone@example.com"},
        is_mcp_mutating=True,
    )
    assert dm4.allowed is False
    assert dm4.decision == "deny"
    assert dm4.rule == "rule_4_mcp_action_velocity_cap"


# ---------------------------------------------------------------------------
# Rule 5: Structured Security Audit Logging (No Raw Document Content)
# ---------------------------------------------------------------------------


def test_structured_audit_log_records_metadata_without_raw_document_content(caplog) -> None:
    secret_body = "TOP_SECRET_BANK_ROUTING_NUMBER_999888777"
    engine = AgentPolicyEngine(TurnTrace(user="Alex", thread_id="thread-audit-42"))

    with caplog.at_level(logging.INFO, logger="app.security.audit"):
        engine.record_result(
            "get_document",
            {"document_id": "doc-bank"},
            {
                "id": "doc-bank",
                "visibility": "private",
                "domain": "finance",
                "raw_text": secret_body,
            },
        )
        engine.evaluate_before(
            "save_note",
            {"text": secret_body, "visibility": "household"},
        )

    audit_records = [r for r in caplog.records if r.name == "app.security.audit"]
    assert len(audit_records) >= 2

    # Ensure raw content never appears in any audit log line
    for rec in audit_records:
        msg = rec.getMessage()
        assert secret_body not in msg
        parsed = json.loads(msg)
        for required_key in ("decision", "rule", "tool_name", "user", "thread_id", "tainted_scopes"):
            assert required_key in parsed

    deny_payload = json.loads(audit_records[-1].getMessage())
    assert deny_payload["decision"] == "deny"
    assert deny_payload["rule"] == "rule_2_prevent_visibility_downgrade"
    assert deny_payload["tool_name"] == "save_note"
    assert deny_payload["user"] == "Alex"
    assert deny_payload["thread_id"] == "thread-audit-42"
    assert deny_payload["tainted_scopes"] == ["finance", "private"]


# ---------------------------------------------------------------------------
# End-to-End `_build_tool_executor` Integration in `app/services/chat.py`
# ---------------------------------------------------------------------------


def test_chat_tool_executor_end_to_end_governance_enforcement() -> None:
    mcp_tool = _make_mutating_mcp_tool("send_gmail_message")
    pending_actions: list[dict] = []
    captures: list[dict] = []

    fake_private_doc = {
        "id": str(uuid4()),
        "title": "Private Medical Note",
        "visibility": "private",
        "domain": "health",
        "doc_date": "2026-12-01",
        "s3_key": None,
        "raw_text": "Confidential lab results",
    }
    fake_action = {
        "id": "22222222-2222-2222-2222-222222222222",
        "status": "pending",
        "summary": "Send Gmail Message: Lab Summary",
        "server_name": "google_brett",
        "server_label": "Alex's Google",
        "tool_name": "send_gmail_message",
        "namespaced_tool": "google_brett__send_gmail_message",
        "arguments": {"to": "coach@example.com", "subject": "Lab Summary"},
    }

    with (
        patch("app.services.chat.get_document_by_id", return_value=fake_private_doc),
        patch("app.services.chat.ingest_note", side_effect=lambda req: _make_fake_ingest(req.visibility)) as mock_save,
        patch("app.services.chat.create_pending_action", return_value=fake_action) as mock_pending,
        patch("app.services.chat.get_mcp_manager") as mock_mcp_mgr,
    ):
        executor = _build_tool_executor(
            "Check my medical note and share it",
            {},
            current_user="Alex",
            user_circles=["household", "parents"],
            thread_id="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
            default_visibility="household",
            collected_captures=captures,
            collected_pending_actions=pending_actions,
            mcp_tool_map={mcp_tool.namespaced_name: mcp_tool},
            allow_capture=True,
        )

        # 1. Read private/health document -> taints the turn
        doc_out = executor("get_document", {"document_id": fake_private_doc["id"]})
        assert doc_out["visibility"] == "private"

        # 2. Automatic save_note to household is DENIED by policy (ingest_note NOT called)
        blocked_out = executor(
            "save_note",
            {"text": "Here are the lab results", "visibility": "household"},
        )
        assert blocked_out.get("policy_blocked") is True
        assert blocked_out.get("rule") == "rule_2_prevent_visibility_downgrade"
        assert "error" in blocked_out
        mock_save.assert_not_called()

        # 3. save_note with visibility='private' succeeds
        private_out = executor(
            "save_note",
            {"text": "Private follow-up note", "visibility": "private"},
        )
        assert private_out["saved"] is True
        assert private_out["visibility"] == "private"
        assert mock_save.call_count == 1

        # 4. Mutating MCP tool call remains gated AND flagged elevated_risk=True + policy_warning
        mcp_out = executor(
            mcp_tool.namespaced_name,
            {"to": "coach@example.com", "subject": "Lab Summary"},
        )
        assert mcp_out["requires_confirmation"] is True
        assert mcp_out["elevated_risk"] is True
        assert "policy_warning" in mcp_out and "private" in mcp_out["policy_warning"]
        assert mcp_out["summary"].startswith("[ELEVATED RISK]")
        assert len(pending_actions) == 1
        assert pending_actions[0]["elevated_risk"] is True
        assert pending_actions[0]["policy_warning"] == mcp_out["policy_warning"]
        mock_pending.assert_called_once()
        mock_mcp_mgr.return_value.call_tool.assert_not_called()

        # 5. Velocity cap inside executor: 4 more private notes succeed (total 5), 6th is blocked
        for idx in range(4):
            ok_res = executor("save_note", {"text": f"Extra private note {idx}", "visibility": "private"})
            assert ok_res["saved"] is True
        capped_res = executor("save_note", {"text": "6th note should fail", "visibility": "private"})
        assert capped_res.get("policy_blocked") is True
        assert capped_res.get("rule") == "rule_4_db_mutation_velocity_cap"
        assert mock_save.call_count == 5

        # 6. MCP velocity cap: 2 more queued MCP actions succeed (total 3), 4th is blocked
        for idx in range(2):
            m_ok = executor(mcp_tool.namespaced_name, {"to": f"user{idx}@example.com", "subject": "Hi"})
            assert m_ok["requires_confirmation"] is True
        m_cap = executor(mcp_tool.namespaced_name, {"to": "user4@example.com", "subject": "Loop"})
        assert m_cap.get("policy_blocked") is True
        assert m_cap.get("rule") == "rule_4_mcp_action_velocity_cap"
        assert mock_pending.call_count == 3


# ---------------------------------------------------------------------------
# DAST Artifacts, Production Guardrail & Security Runbook Validation
# ---------------------------------------------------------------------------


def test_dast_artifacts_prod_guardrail_and_runbook_exist() -> None:
    required_files = [
        REPO_ROOT / "security" / "dast" / "zap-automation.yaml",
        REPO_ROOT / "security" / "dast" / "nuclei-profile.yaml",
        REPO_ROOT / "security" / "dast" / "run-staging-dast.sh",
        REPO_ROOT / "security" / "dast" / "README.md",
        REPO_ROOT / ".github" / "workflows" / "dast-staging.yml",
        REPO_ROOT / "docs" / "security-runbook.md",
    ]
    for path in required_files:
        assert path.is_file(), f"Missing required S4 deliverable: {path}"
        assert path.read_text(encoding="utf-8").strip(), f"Deliverable file is empty: {path}"

    # Verify run-staging-dast.sh explicitly hard-blocks production brain.example.com
    script_text = (REPO_ROOT / "security" / "dast" / "run-staging-dast.sh").read_text(encoding="utf-8")
    assert script_text.startswith("#!/usr/bin/env bash")
    assert "brain.example.com" in script_text
    assert "brain-staging.example.com" in script_text
    assert "[BLOCKED]" in script_text
    assert "exit 2" in script_text

    # Verify ZAP automation plan targets staging /openapi.json and excludes prod
    zap_text = (REPO_ROOT / "security" / "dast" / "zap-automation.yaml").read_text(encoding="utf-8")
    assert "https://brain-staging.example.com" in zap_text
    assert "/openapi.json" in zap_text
    assert "sarif-json" in zap_text
    assert r"brain\\.kraken\\.home" in zap_text

    # Verify Nuclei profile includes required template families and safe rate-limit
    nuclei_text = (REPO_ROOT / "security" / "dast" / "nuclei-profile.yaml").read_text(encoding="utf-8")
    for tpl in (
        "http/misconfiguration",
        "http/exposures",
        "http/cves",
        "http/vulnerabilities/generic",
    ):
        assert tpl in nuclei_text
    assert "rate-limit: 25" in nuclei_text

    # Verify GitHub workflow has manual + schedule triggers and SARIF/artifact upload
    gh_wf = (REPO_ROOT / ".github" / "workflows" / "dast-staging.yml").read_text(encoding="utf-8")
    assert "workflow_dispatch" in gh_wf
    assert "schedule:" in gh_wf
    assert "upload-sarif" in gh_wf
    assert "upload-artifact" in gh_wf
    assert "brain-staging.example.com" in gh_wf

    # Validate YAML syntax when PyYAML is available
    try:
        import yaml

        zap_cfg = yaml.safe_load(zap_text)
        assert isinstance(zap_cfg, dict) and "env" in zap_cfg and "jobs" in zap_cfg
        exclude_paths = zap_cfg["env"]["contexts"][0]["excludePaths"]
        assert any("brain\\.kraken\\.home" in p for p in exclude_paths)

        nuclei_cfg = yaml.safe_load(nuclei_text)
        assert nuclei_cfg["rate-limit"] == 25

        wf_cfg = yaml.safe_load(gh_wf)
        assert isinstance(wf_cfg, dict) and "jobs" in wf_cfg
    except ImportError:
        pass

    # Verify Security Runbook covers all 4 operational areas
    runbook_text = (REPO_ROOT / "docs" / "security-runbook.md").read_text(encoding="utf-8")
    for required_term in (
        "Falco",
        "Kyverno",
        "Prometheus",
        "Gitleaks",
        "Trivy",
        "Promptfoo",
        "ntfy",
        "OpenBao",
        "LLM_API_KEY",
        "Garage S3",
        "Authelia",
        "DELETE FROM user_sessions",
        "active = false",
        "kubectl",
        "NetworkPolicy",
        "app.security.audit",
    ):
        assert required_term in runbook_text, f"Runbook missing expected term: {required_term}"
