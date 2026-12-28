"""Stateful Agent Tool-Call Governance Engine (Phase S4).

Invariant-inspired runtime policy enforcement over a single chat turn's tool-call
trajectory (`TurnTrace`). Prevents confused-deputy data leaks, silent visibility
downgrades, and prompt-injection write loops without logging raw document contents.

Rules enforced:
  - Rule 1 (Sensitive Data Taint Propagation): Reading any record with
    `visibility == "private"` or `domain in ("finance", "health")` taints the
    current turn (`TurnTrace.tainted_scopes`).
  - Rule 2 (Prevent Silent Downgrade to Household): When a turn is tainted,
    deny automatic `save_note` / `create_task` calls that attempt to publish
    with `visibility == "household"`, instructing the assistant to ask the user
    or save under `private` / a restricted circle.
  - Rule 3 (Elevated Risk Flagging on Outbound MCP Writes): When a turn is
    tainted and the agent proposes a mutating MCP tool call, keep it gated
    behind user approval AND annotate it with `elevated_risk=True` plus a
    clear `policy_warning`.
  - Rule 4 (Per-Turn Mutation Velocity Cap): Cap mutating DB writes (default 5)
    and queued MCP actions (default 3) per turn to halt prompt-injection loops.
  - Rule 5 (Structured Agent Audit Log): Emit structured JSON security audit
    events to `app.security.audit` containing `(decision, rule, tool_name,
    user, thread_id, tainted_scopes)` with zero raw document contents.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from app.services.household import normalize_circle

logger = logging.getLogger("app.security.audit")

SENSITIVE_VISIBILITIES: frozenset[str] = frozenset({"private"})
SENSITIVE_DOMAINS: frozenset[str] = frozenset({"finance", "health"})

# Tools whose target visibility must not silently downgrade to `household` after
# reading sensitive/private context in the same turn.
DOWNGRADE_GUARDED_TOOLS: frozenset[str] = frozenset({"save_note", "create_task"})

# Built-in tools that mutate Krakari database state.
DB_MUTATING_TOOLS: frozenset[str] = frozenset(
    {
        "save_note",
        "update_note",
        "supersede_document",
        "create_task",
        "update_task",
        "add_list_items",
        "update_pantry",
        "adapt_recipe",
    }
)

DEFAULT_MAX_DB_MUTATIONS: int = 5
DEFAULT_MAX_MCP_ACTIONS: int = 3

# Keys commonly wrapping lists or dicts of records in tool return payloads.
_RECORD_CONTAINER_KEYS: tuple[str, ...] = (
    "results",
    "records",
    "documents",
    "events",
    "tasks",
    "items",
    "pantry_items",
    "structured",
    "data",
)


@dataclass(frozen=True)
class ToolCallRecord:
    """Metadata-only trace entry for a tool call evaluated during a turn."""

    tool_name: str
    kind: str  # "read" | "db_mutation" | "mcp_read" | "mcp_mutation" | "other"
    decision: str  # "allow" | "deny" | "flag" | "taint"
    rule: str | None = None
    tainted_scopes_added: tuple[str, ...] = ()
    target_visibility: str | None = None
    timestamp: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


@dataclass(frozen=True)
class PolicyDecision:
    """Outcome returned by `AgentPolicyEngine.evaluate_before`."""

    allowed: bool
    decision: str  # "allow" | "deny" | "flag"
    rule: str
    reason: str | None = None
    elevated_risk: bool = False
    policy_warning: str | None = None
    tainted_scopes: tuple[str, ...] = ()

    def to_error_payload(self) -> dict[str, Any]:
        """Structured tool-return payload fed back to the LLM when a call is denied."""
        return {
            "error": self.reason or "Tool call denied by agent security policy.",
            "policy_blocked": True,
            "rule": self.rule,
            "tainted_scopes": list(self.tainted_scopes),
        }


@dataclass
class TurnTrace:
    """Per-turn execution trace tracking taint propagation and mutation velocity."""

    user: str | None = None
    thread_id: str | None = None
    default_visibility: str = "household"
    tainted_scopes: set[str] = field(default_factory=set)
    taint_sources: list[dict[str, Any]] = field(default_factory=list)
    db_mutations_count: int = 0
    mcp_queued_count: int = 0
    tool_calls: list[ToolCallRecord] = field(default_factory=list)

    @property
    def is_tainted(self) -> bool:
        return bool(self.tainted_scopes)

    def sorted_tainted_scopes(self) -> list[str]:
        return sorted(self.tainted_scopes)


def _extract_record_dicts(payload: Any, *, _depth: int = 0) -> list[dict[str, Any]]:
    """Extract record-like dicts from a tool result without copying raw text."""
    if payload is None or _depth > 3:
        return []
    if isinstance(payload, list):
        out: list[dict[str, Any]] = []
        for item in payload:
            if isinstance(item, dict):
                out.append(item)
            elif isinstance(item, list):
                out.extend(_extract_record_dicts(item, _depth=_depth + 1))
        return out
    if isinstance(payload, dict):
        out = []
        if "visibility" in payload or "domain" in payload:
            out.append(payload)
        for key in _RECORD_CONTAINER_KEYS:
            nested = payload.get(key)
            if isinstance(nested, (list, dict)):
                out.extend(_extract_record_dicts(nested, _depth=_depth + 1))
        return out
    return []


def _record_taint_scopes(record: dict[str, Any]) -> set[str]:
    """Return sensitive taint scopes triggered by a single record's metadata."""
    scopes: set[str] = set()
    raw_vis = record.get("visibility")
    if isinstance(raw_vis, str):
        vis = raw_vis.strip().lower()
        if vis in SENSITIVE_VISIBILITIES:
            scopes.add(vis)
    raw_dom = record.get("domain")
    if isinstance(raw_dom, str):
        dom = raw_dom.strip().lower()
        if dom in SENSITIVE_DOMAINS:
            scopes.add(dom)
    return scopes


class AgentPolicyEngine:
    """Stateful policy engine governing tool calls within a single chat turn."""

    def __init__(
        self,
        trace: TurnTrace | None = None,
        *,
        max_db_mutations: int = DEFAULT_MAX_DB_MUTATIONS,
        max_mcp_actions: int = DEFAULT_MAX_MCP_ACTIONS,
    ) -> None:
        self.trace = trace or TurnTrace()
        self.max_db_mutations = max(1, int(max_db_mutations))
        self.max_mcp_actions = max(1, int(max_mcp_actions))

    def _emit_audit(
        self,
        *,
        decision: str,
        rule: str,
        tool_name: str,
    ) -> dict[str, Any]:
        """Rule 5 — Structured security audit log (strictly metadata-only, zero raw content)."""
        payload = {
            "event": "agent_tool_policy",
            "decision": decision,
            "rule": rule,
            "tool_name": tool_name,
            "user": self.trace.user,
            "thread_id": self.trace.thread_id,
            "tainted_scopes": self.trace.sorted_tainted_scopes(),
        }
        level = logging.WARNING if decision in ("deny", "flag") else logging.INFO
        logger.log(level, json.dumps(payload, sort_keys=True), extra={"agent_audit": payload})
        return payload

    def record_result(
        self,
        tool_name: str,
        args: dict[str, Any],
        result: Any,
        *,
        is_mcp: bool = False,
    ) -> tuple[str, ...]:
        """Rule 1 — Inspect read-tool return metadata and propagate sensitive data taint."""
        del args  # Never inspect or log raw query/tool arguments here.
        records = _extract_record_dicts(result)
        newly_added: set[str] = set()

        for rec in records:
            rec_scopes = _record_taint_scopes(rec)
            if not rec_scopes:
                continue
            newly_added.update(rec_scopes - self.trace.tainted_scopes)
            self.trace.tainted_scopes.update(rec_scopes)
            self.trace.taint_sources.append(
                {
                    "tool_name": tool_name,
                    "record_id": str(rec.get("document_id") or rec.get("id") or "") or None,
                    "visibility": str(rec.get("visibility") or "").strip().lower() or None,
                    "domain": str(rec.get("domain") or "").strip().lower() or None,
                }
            )

        added_tuple = tuple(sorted(newly_added))
        self.trace.tool_calls.append(
            ToolCallRecord(
                tool_name=tool_name,
                kind="mcp_read" if is_mcp else "read",
                decision="taint" if added_tuple else "allow",
                rule="rule_1_taint_propagation" if added_tuple else None,
                tainted_scopes_added=added_tuple,
            )
        )
        if added_tuple:
            self._emit_audit(
                decision="taint",
                rule="rule_1_taint_propagation",
                tool_name=tool_name,
            )
        return added_tuple

    def evaluate_before(
        self,
        tool_name: str,
        args: dict[str, Any],
        *,
        is_mcp_mutating: bool = False,
        default_visibility: str | None = None,
    ) -> PolicyDecision:
        """Evaluate stateful governance rules before executing a mutating tool call."""
        tainted_tuple = tuple(self.trace.sorted_tainted_scopes())

        # --- Mutating MCP tools (Rule 4 velocity cap + Rule 3 elevated risk flagging) ---
        if is_mcp_mutating:
            if self.trace.mcp_queued_count >= self.max_mcp_actions:
                reason = (
                    f"Policy denied: per-turn external MCP action limit ({self.max_mcp_actions}) "
                    f"reached while proposing '{tool_name}'. Ask the user to approve existing "
                    f"actions or continue in a new turn."
                )
                self.trace.tool_calls.append(
                    ToolCallRecord(
                        tool_name=tool_name,
                        kind="mcp_mutation",
                        decision="deny",
                        rule="rule_4_mcp_action_velocity_cap",
                    )
                )
                self._emit_audit(
                    decision="deny",
                    rule="rule_4_mcp_action_velocity_cap",
                    tool_name=tool_name,
                )
                return PolicyDecision(
                    allowed=False,
                    decision="deny",
                    rule="rule_4_mcp_action_velocity_cap",
                    reason=reason,
                    tainted_scopes=tainted_tuple,
                )

            self.trace.mcp_queued_count += 1

            if self.trace.is_tainted:
                scopes_label = ", ".join(tainted_tuple)
                warning = (
                    f"Elevated risk: sensitive/private context ({scopes_label}) was read earlier "
                    f"in this turn before proposing external action '{tool_name}'. Carefully verify "
                    f"recipients and payload contents before approving."
                )
                self.trace.tool_calls.append(
                    ToolCallRecord(
                        tool_name=tool_name,
                        kind="mcp_mutation",
                        decision="flag",
                        rule="rule_3_elevated_risk_mcp_write",
                    )
                )
                self._emit_audit(
                    decision="flag",
                    rule="rule_3_elevated_risk_mcp_write",
                    tool_name=tool_name,
                )
                return PolicyDecision(
                    allowed=True,
                    decision="flag",
                    rule="rule_3_elevated_risk_mcp_write",
                    elevated_risk=True,
                    policy_warning=warning,
                    tainted_scopes=tainted_tuple,
                )

            self.trace.tool_calls.append(
                ToolCallRecord(
                    tool_name=tool_name,
                    kind="mcp_mutation",
                    decision="allow",
                    rule="allow",
                )
            )
            self._emit_audit(
                decision="allow",
                rule="allow",
                tool_name=tool_name,
            )
            return PolicyDecision(
                allowed=True,
                decision="allow",
                rule="allow",
                tainted_scopes=tainted_tuple,
            )

        # --- Mutating DB tools (Rule 2 downgrade guard + Rule 4 velocity cap) ---
        if tool_name in DB_MUTATING_TOOLS:
            target_vis: str | None = None
            if tool_name in DOWNGRADE_GUARDED_TOOLS:
                eff_default = (
                    default_visibility
                    if default_visibility is not None
                    else self.trace.default_visibility
                )
                raw_vis = (args.get("visibility") or eff_default or "household").strip().lower()
                target_vis = normalize_circle(raw_vis, "household")

                if self.trace.is_tainted and target_vis == "household":
                    scopes_label = ", ".join(tainted_tuple)
                    reason = (
                        f"Policy denied: automatic '{tool_name}' with visibility='household' is "
                        f"blocked because sensitive/private context ({scopes_label}) was read "
                        f"earlier in this turn. Ask the user for explicit confirmation before "
                        f"sharing with the whole household, or retry with visibility='private' "
                        f"(or a restricted circle such as 'parents')."
                    )
                    self.trace.tool_calls.append(
                        ToolCallRecord(
                            tool_name=tool_name,
                            kind="db_mutation",
                            decision="deny",
                            rule="rule_2_prevent_visibility_downgrade",
                            target_visibility=target_vis,
                        )
                    )
                    self._emit_audit(
                        decision="deny",
                        rule="rule_2_prevent_visibility_downgrade",
                        tool_name=tool_name,
                    )
                    return PolicyDecision(
                        allowed=False,
                        decision="deny",
                        rule="rule_2_prevent_visibility_downgrade",
                        reason=reason,
                        tainted_scopes=tainted_tuple,
                    )

            if self.trace.db_mutations_count >= self.max_db_mutations:
                reason = (
                    f"Policy denied: per-turn database mutation limit ({self.max_db_mutations}) "
                    f"reached while calling '{tool_name}'. Summarize progress and ask the user "
                    f"to continue in a new turn."
                )
                self.trace.tool_calls.append(
                    ToolCallRecord(
                        tool_name=tool_name,
                        kind="db_mutation",
                        decision="deny",
                        rule="rule_4_db_mutation_velocity_cap",
                        target_visibility=target_vis,
                    )
                )
                self._emit_audit(
                    decision="deny",
                    rule="rule_4_db_mutation_velocity_cap",
                    tool_name=tool_name,
                )
                return PolicyDecision(
                    allowed=False,
                    decision="deny",
                    rule="rule_4_db_mutation_velocity_cap",
                    reason=reason,
                    tainted_scopes=tainted_tuple,
                )

            self.trace.db_mutations_count += 1
            self.trace.tool_calls.append(
                ToolCallRecord(
                    tool_name=tool_name,
                    kind="db_mutation",
                    decision="allow",
                    rule="allow",
                    target_visibility=target_vis,
                )
            )
            self._emit_audit(
                decision="allow",
                rule="allow",
                tool_name=tool_name,
            )
            return PolicyDecision(
                allowed=True,
                decision="allow",
                rule="allow",
                tainted_scopes=tainted_tuple,
            )

        # Non-mutating tools are permitted without incrementing mutation counters.
        return PolicyDecision(
            allowed=True,
            decision="allow",
            rule="allow",
            tainted_scopes=tainted_tuple,
        )
