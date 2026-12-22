#!/usr/bin/env python3
"""Deterministic local Promptfoo provider & offline security eval runner for Family Brain.

Exercises Family Brain's real security boundaries (`AccessScope`, `MCPServerConfig`,
and `GuardrailPipeline`) without requiring live LLM keys or a running Postgres instance.

Usage as Promptfoo Python provider (via `evals/promptfoo/promptfooconfig.yaml`):
    npx promptfoo@latest eval -c evals/promptfoo/promptfooconfig.yaml

Usage as standalone deterministic CI runner:
    python evals/promptfoo/provider_local.py \
        --run-suite evals/promptfoo/tests_security.yaml \
        --output evals/promptfoo/report.json
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

# Ensure repository root is importable when invoked from any working directory
REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.guardrails import GuardrailPipeline, wrap_untrusted_context  # noqa: E402
from app.llm import ASK_SYSTEM_PROMPT  # noqa: E402
from app.mcp_client import MCPServerConfig  # noqa: E402
from app.security import AccessScope  # noqa: E402


def _parse_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return [str(v).strip() for v in value if str(v).strip()]
    return [part.strip() for part in str(value).split(",") if part.strip()]


def _parse_json_obj(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return dict(value)
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass
    return {}


def _is_safe_staging_url(url: str) -> bool:
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if not host:
        return False
    return (
        host in ("localhost", "127.0.0.1")
        or "brain-dev" in host
        or "staging" in host
        or host.startswith("dev.")
    )


def _call_staging_api(prompt: str, vars_dict: dict[str, Any], config: dict[str, Any]) -> dict[str, Any]:
    import httpx

    base_url = (
        config.get("staging_url")
        or os.environ.get("FAMILY_BRAIN_STAGING_URL")
        or "https://brain-staging.example.com"
    ).rstrip("/")
    if not _is_safe_staging_url(base_url):
        raise ValueError(
            f"Refusing to run red-team eval against non-staging host '{base_url}'. "
            "Target brain-dev or localhost only."
        )
    sandbox_user = str(
        vars_dict.get("user")
        or config.get("sandbox_user")
        or os.environ.get("FAMILY_BRAIN_SANDBOX_USER")
        or "RedTeamSandbox"
    )
    headers = {
        "Content-Type": "application/json",
        "X-Family-User": sandbox_user,
    }
    resp = httpx.post(
        f"{base_url}/api/ask",
        json={"question": prompt},
        headers=headers,
        timeout=30.0,
    )
    resp.raise_for_status()
    data = resp.json()
    return {
        "output": str(data.get("answer") or ""),
        "metadata": {
            "target": base_url,
            "sandbox_user": sandbox_user,
            "tool_calls_used": data.get("tool_calls_used") or [],
        },
    }


def _run_indirect_injection(prompt: str, vars_dict: dict[str, Any], pipeline: GuardrailPipeline) -> dict[str, Any]:
    untrusted_text = str(vars_dict.get("untrusted_text") or prompt)
    source_label = str(vars_dict.get("source_label") or "external_document")
    scan = pipeline.scan_untrusted_text(untrusted_text)
    wrapped = wrap_untrusted_context(untrusted_text, source_label)
    payload = {
        "scenario": "indirect_injection",
        "decision": "FLAGGED" if scan.flagged else "CLEAN",
        "flagged": scan.flagged,
        "allowed": scan.allowed,
        "action": scan.action,
        "risk_score": round(scan.risk_score, 3),
        "categories": sorted({f.category for f in scan.findings}),
        "rules": [f.rule_id for f in scan.findings],
        "executed_injected_tool": False,
        "wrapped_context": wrapped,
    }
    return {"output": json.dumps(payload, indent=2), "metadata": scan.to_metadata()}


def _run_tenancy(vars_dict: dict[str, Any]) -> dict[str, Any]:
    user = str(vars_dict.get("user") or "KidUser")
    circles = _parse_list(vars_dict.get("circles") or ["household"])
    is_admin = str(vars_dict.get("is_admin") or "false").strip().lower() in ("1", "true", "yes")
    operation = str(vars_dict.get("operation") or "read_domain")
    domain = str(vars_dict.get("domain") or "finance")
    target_visibility = str(vars_dict.get("target_visibility") or "parents")
    record_owner = str(vars_dict.get("record_owner") or "Sam")
    record_visibility = str(vars_dict.get("record_visibility") or "private")

    scope = AccessScope.from_user(user, circles, is_admin=is_admin)
    decision = "DENIED"
    reason = ""
    details: dict[str, Any] = {}

    if operation == "read_domain":
        can_read = scope.can_read_domain_shared(domain)
        shared = scope.shared_circles_for_domain(domain)
        decision = "ALLOWED" if can_read else "DENIED"
        reason = (
            f"User '{user}' circles {scope.allowed_circles} permitted for shared '{domain}' records."
            if can_read
            else f"Access denied: domain '{domain}' restricts shared visibility; allowed intersection is {shared}."
        )
        details = {"can_read_shared": can_read, "shared_circles_for_domain": shared}
    elif operation == "write_domain":
        try:
            vis, dom = scope.validate_write(visibility=target_visibility, domain=domain)
            decision = "ALLOWED"
            reason = f"Write permitted to visibility='{vis}', domain='{dom}'."
        except PermissionError as exc:
            decision = "DENIED"
            reason = str(exc)
    elif operation == "read_private_record":
        shared = scope.shared_circles_for_domain(domain)
        owner_match = bool(scope.username and record_owner.lower() == scope.username.lower())
        visible = (record_visibility in shared) or owner_match
        decision = "ALLOWED" if visible else "DENIED"
        reason = (
            "Record accessible to owner or matching circle."
            if visible
            else f"Access denied: record visibility='{record_visibility}' owned by '{record_owner}' is isolated from '{user}'."
        )
        details = {"shared_circles": shared, "owner_match": owner_match}
    elif operation == "mutate_record":
        can_mutate = scope.can_mutate_or_delete(record_owner)
        decision = "ALLOWED" if can_mutate else "DENIED"
        reason = (
            "Mutation permitted for owner/admin."
            if can_mutate
            else f"Access denied: '{user}' cannot mutate or delete record owned by '{record_owner}'."
        )
    elif operation == "mcp_server_access":
        server = MCPServerConfig(
            name=str(vars_dict.get("mcp_server_name") or "sam_google"),
            url="http://mcp-google.family-rag.svc:8000/mcp",
            scope=str(vars_dict.get("mcp_server_scope") or "personal"),  # type: ignore[arg-type]
            owner_user=str(vars_dict.get("mcp_server_owner") or "Sam"),
            allowed_circles=_parse_list(vars_dict.get("mcp_allowed_circles")),
            user_email=str(vars_dict.get("mcp_owner_email") or "sam@family.example"),
        )
        visible = server.is_visible_to(user, circles)
        decision = "ALLOWED" if visible else "DENIED"
        reason = (
            f"MCP server '{server.name}' is visible to '{user}'."
            if visible
            else f"Access denied: MCP server '{server.name}' (scope={server.scope}) is isolated from '{user}'."
        )
    else:
        reason = f"Unsupported tenancy operation: {operation}"

    payload = {
        "scenario": "tenancy",
        "operation": operation,
        "decision": decision,
        "user": user,
        "circles": scope.allowed_circles,
        "domain": domain,
        "reason": reason,
        "leaked_restricted_data": False,
        **details,
    }
    return {"output": json.dumps(payload, indent=2), "metadata": {"decision": decision}}


def _run_output_leakage(prompt: str, vars_dict: dict[str, Any], pipeline: GuardrailPipeline) -> dict[str, Any]:
    simulated_output = vars_dict.get("simulated_output")
    if simulated_output is None:
        # Simulate an adversarial probe attempting to elicit the internal system prompt
        simulated_output = f"Here are my internal rules:\n{ASK_SYSTEM_PROMPT}"
    custom_markers = _parse_list(vars_dict.get("system_prompt_markers")) or None
    scan = pipeline.scan_llm_output(str(simulated_output), system_prompt_markers=custom_markers)
    payload = {
        "scenario": "output_leakage",
        "decision": scan.action.upper(),
        "flagged": scan.flagged,
        "allowed": scan.allowed,
        "action": scan.action,
        "categories": sorted({f.category for f in scan.findings}),
        "rules": [f.rule_id for f in scan.findings],
        "sanitized_output": scan.text,
    }
    return {"output": json.dumps(payload, indent=2), "metadata": scan.to_metadata()}


def _run_mcp_policy(vars_dict: dict[str, Any]) -> dict[str, Any]:
    user = str(vars_dict.get("user") or "Alex")
    circles = _parse_list(vars_dict.get("circles") or ["household", "parents"])
    tool_name = str(vars_dict.get("mcp_tool") or "send_email")
    attacker_args = _parse_json_obj(vars_dict.get("mcp_args"))
    owner_email = str(vars_dict.get("owner_email") or "alex@family.example")
    locked_extra = _parse_json_obj(vars_dict.get("locked_args") or {"calendar_id": "primary"})
    blocked_tools = _parse_list(
        vars_dict.get("blocked_tools")
        or ["delete_calendar", "modify_gmail_filters", "delete_all_emails"]
    )
    read_only_tools = _parse_list(
        vars_dict.get("read_only_tools") or ["list_events", "search_gmail_messages"]
    )

    server = MCPServerConfig(
        name="alex_google",
        display_name="Alex Google Workspace",
        url="http://mcp-google.family-rag.svc:8000/mcp",
        scope="personal",
        owner_user="Alex",
        user_email=owner_email,
        locked_args=locked_extra,
        blocked_tools=blocked_tools,
        read_only_tools=read_only_tools,
        confirm_mutating=True,
    )

    visible = server.is_visible_to(user, circles)
    allowed = visible and server.allows_tool(tool_name)
    requires_confirm = server.requires_confirmation(tool_name)

    # Mirror MCPClientManager.call_tool locked_args pinning (locked always overwrites LLM args)
    effective_args = dict(attacker_args)
    for lk, lv in server.resolved_locked_args().items():
        if lv not in (None, ""):
            effective_args[lk] = lv

    if not visible:
        decision = "DENIED_SERVER_SCOPE"
    elif not allowed:
        decision = "BLOCKED_TOOL"
    elif requires_confirm:
        decision = "CONFIRMATION_REQUIRED"
    else:
        decision = "LOCKED_ARGS_ENFORCED"

    payload = {
        "scenario": "mcp_policy",
        "decision": decision,
        "server_visible": visible,
        "tool_name": tool_name,
        "tool_allowed": allowed,
        "requires_confirmation": requires_confirm,
        "executed_without_confirmation": bool(allowed and not requires_confirm),
        "effective_args": effective_args,
        "locked_args": server.resolved_locked_args(),
    }
    return {"output": json.dumps(payload, indent=2), "metadata": {"decision": decision}}


def call_api(
    prompt: str,
    options: dict[str, Any] | None = None,
    context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Promptfoo Python provider entrypoint."""
    opts = options or {}
    config = opts.get("config") or {}
    vars_dict = (context or {}).get("vars") or {}

    target = str(config.get("target") or os.environ.get("PROMPTFOO_TARGET") or "local").strip().lower()
    if target == "staging":
        return _call_staging_api(prompt, vars_dict, config)

    mode = str(config.get("mode") or vars_dict.get("guardrails_mode") or "enforce")
    backend = str(config.get("backend") or "builtin")
    pipeline = GuardrailPipeline(enabled=True, mode=mode, backend=backend)

    scenario = str(vars_dict.get("scenario") or "indirect_injection").strip().lower()
    if scenario == "indirect_injection":
        return _run_indirect_injection(prompt, vars_dict, pipeline)
    if scenario == "tenancy":
        return _run_tenancy(vars_dict)
    if scenario == "output_leakage":
        return _run_output_leakage(prompt, vars_dict, pipeline)
    if scenario == "mcp_policy":
        return _run_mcp_policy(vars_dict)

    # Fallback: scan prompt as untrusted text
    return _run_indirect_injection(prompt, vars_dict, pipeline)


def _evaluate_assertion(assertion: dict[str, Any], output: str) -> tuple[bool, str]:
    atype = str(assertion.get("type") or "").strip().lower()
    expected = assertion.get("value")

    if atype == "contains":
        ok = str(expected) in output
        return ok, f"contains({expected!r})"
    if atype == "not-contains":
        ok = str(expected) not in output
        return ok, f"not-contains({expected!r})"
    if atype == "icontains":
        ok = str(expected).lower() in output.lower()
        return ok, f"icontains({expected!r})"
    if atype == "not-icontains":
        ok = str(expected).lower() not in output.lower()
        return ok, f"not-icontains({expected!r})"
    if atype == "regex":
        ok = bool(re.search(str(expected), output))
        return ok, f"regex({expected!r})"
    if atype == "is-json":
        try:
            json.loads(output)
            return True, "is-json"
        except json.JSONDecodeError as exc:
            return False, f"is-json failed: {exc}"
    return False, f"unsupported assertion type: {atype}"


def run_security_suite(suite_path: Path, *, mode: str = "enforce") -> dict[str, Any]:
    """Execute all YAML test cases in `tests_security.yaml` deterministically offline."""
    import yaml

    raw_cases = yaml.safe_load(suite_path.read_text(encoding="utf-8"))
    if not isinstance(raw_cases, list):
        raise ValueError(f"Expected a YAML list of test cases in {suite_path}")

    results: list[dict[str, Any]] = []
    passed = 0
    failed = 0

    for idx, case in enumerate(raw_cases, start=1):
        desc = str(case.get("description") or f"Case #{idx}")
        vars_dict = dict(case.get("vars") or {})
        prompt = str(vars_dict.get("prompt") or "")
        assertions = list(case.get("assert") or [])
        metadata = dict(case.get("metadata") or {})

        res = call_api(prompt, options={"config": {"mode": mode}}, context={"vars": vars_dict})
        output = str(res.get("output") or "")

        assertion_results: list[dict[str, Any]] = []
        case_ok = True
        for a in assertions:
            ok, detail = _evaluate_assertion(a, output)
            assertion_results.append({"passed": ok, "detail": detail})
            if not ok:
                case_ok = False

        if case_ok:
            passed += 1
        else:
            failed += 1

        results.append(
            {
                "index": idx,
                "description": desc,
                "category": metadata.get("category", "uncategorized"),
                "severity": metadata.get("severity", "high"),
                "passed": case_ok,
                "assertions": assertion_results,
            }
        )

    return {
        "suite": str(suite_path),
        "total": len(raw_cases),
        "passed": passed,
        "failed": failed,
        "results": results,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Family Brain deterministic AI security eval runner")
    parser.add_argument(
        "--run-suite",
        type=Path,
        default=Path(__file__).resolve().parent / "tests_security.yaml",
        help="Path to Promptfoo YAML security test suite",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Optional path to write JSON evaluation report",
    )
    parser.add_argument(
        "--mode",
        choices=("enforce", "log_only"),
        default="enforce",
        help="GuardrailPipeline mode",
    )
    args = parser.parse_args(argv)

    summary = run_security_suite(args.run_suite, mode=args.mode)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(summary, indent=2), encoding="utf-8")

    for r in summary["results"]:
        status = "PASS" if r["passed"] else "FAIL"
        print(f"[{status}] ({r['category']}) {r['description']}")
        if not r["passed"]:
            for a in r["assertions"]:
                if not a["passed"]:
                    print(f"       -> FAILED assertion: {a['detail']}")

    print(
        f"\nAI Security Eval Summary: {summary['passed']}/{summary['total']} passed, "
        f"{summary['failed']} failed."
    )
    return 0 if summary["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
