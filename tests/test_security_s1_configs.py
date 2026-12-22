"""Unit tests validating Phase S1 (Shift-Left & Supply Chain Security) artifacts."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]


def _load_yaml(rel_path: str) -> dict[str, Any]:
    path = REPO_ROOT / rel_path
    assert path.is_file(), f"Expected YAML file missing: {rel_path}"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict), f"{rel_path} must parse as a YAML mapping"
    return data


def _workflow_triggers(workflow: dict[str, Any]) -> dict[str, Any]:
    # PyYAML parses unquoted `on:` as boolean True under YAML 1.1 rules.
    triggers = workflow.get("on")
    if triggers is None:
        triggers = workflow.get(True)
    assert isinstance(triggers, dict), "Workflow must define an `on:` trigger mapping"
    return triggers


def test_gitleaks_config_valid_and_rules_match_expected_secrets() -> None:
    path = REPO_ROOT / ".gitleaks.toml"
    assert path.is_file(), ".gitleaks.toml must exist"

    cfg = tomllib.loads(path.read_text(encoding="utf-8"))
    assert cfg.get("extend", {}).get("useDefault") is True

    rules = cfg.get("rules")
    assert isinstance(rules, list) and len(rules) >= 4
    rules_by_id = {rule["id"]: rule for rule in rules}

    # Verify required custom secret rules exist
    assert "openbao-root-or-service-token" in rules_by_id
    assert "authelia-argon2id-hash" in rules_by_id
    assert "gemini-api-key" in rules_by_id
    assert "openai-api-key" in rules_by_id

    # Compile and verify each rule regex against synthetic fixtures (assembled dynamically)
    openbao_sample = "hvs." + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4"
    assert re.search(rules_by_id["openbao-root-or-service-token"]["regex"], openbao_sample)

    argon2_sample = "$argon2id$v=19$m=65536,t=3,p=4$" + "c29tZXNhbHR2YWx1ZTE2" + "$" + "YWJjZGVmZ2hpamtsbW5vcHFyc3R1dnd4eXoxMjM0NTY="
    assert re.search(rules_by_id["authelia-argon2id-hash"]["regex"], argon2_sample)

    gemini_sample = "AIza" + "SyDaBcDeFgHiJkLmNoPqRsTuVwXyZ012345"
    assert re.search(rules_by_id["gemini-api-key"]["regex"], gemini_sample)

    openai_sample = "sk-proj-" + "AbCdEfGhIjKlMnOpQrStUvWxYz0123456789"
    assert re.search(rules_by_id["openai-api-key"]["regex"], openai_sample)

    # Verify allowlists for test fixtures, .env.example, and changeme placeholders
    allowlist = cfg.get("allowlist", {})
    allow_paths = allowlist.get("paths", [])
    allow_regexes = allowlist.get("regexes", [])
    allow_stopwords = allowlist.get("stopwords", [])

    assert any(re.search(pat, "tests/test_example.py") for pat in allow_paths)
    assert any(re.search(pat, ".env.example") for pat in allow_paths)
    assert any(re.search(pat, "changeme") for pat in allow_regexes) or "changeme" in allow_stopwords


def test_pre_commit_config_has_required_security_hooks() -> None:
    cfg = _load_yaml(".pre-commit-config.yaml")
    repos = cfg.get("repos")
    assert isinstance(repos, list) and len(repos) >= 3

    hook_ids: set[str] = set()
    for repo in repos:
        assert repo.get("repo"), "Each pre-commit repo entry must specify `repo`"
        assert repo.get("rev"), "Each pre-commit repo entry must pin `rev`"
        for hook in repo.get("hooks", []):
            hook_ids.add(hook["id"])

    required_hooks = {
        "gitleaks",
        "ruff",
        "trailing-whitespace",
        "detect-private-key",
        "check-yaml",
    }
    missing = required_hooks - hook_ids
    assert not missing, f"Missing required pre-commit hooks: {sorted(missing)}"


def test_semgrep_custom_rules_valid_and_accurate() -> None:
    cfg = _load_yaml(".semgrep/family-brain.yml")
    rules = cfg.get("rules")
    assert isinstance(rules, list)

    rules_by_id = {rule["id"]: rule for rule in rules}
    expected_ids = {
        "fastapi-route-missing-auth",
        "svelte-unsafe-raw-html",
        "httpx-ssrf-follow-redirects",
        "sql-fstring-interpolation",
    }
    assert expected_ids.issubset(rules_by_id.keys())

    for rule_id in expected_ids:
        rule = rules_by_id[rule_id]
        assert rule.get("languages"), f"{rule_id} missing languages"
        assert rule.get("severity") == "ERROR", f"{rule_id} must be ERROR severity"
        assert rule.get("message"), f"{rule_id} missing message"
        assert rule.get("paths", {}).get("include"), f"{rule_id} must scope paths.include"

    # Validate fastapi-route-missing-auth path exemption regex
    auth_rule = rules_by_id["fastapi-route-missing-auth"]
    path_regex = next(
        p["metavariable-regex"]["regex"]
        for p in auth_rule["patterns"]
        if isinstance(p, dict) and p.get("metavariable-regex", {}).get("metavariable") == "$PATH"
    )
    compiled_path = re.compile(path_regex)
    # Public routes must NOT match (exempt)
    for exempt in ('"/health"', '"/healthz"', '"/api/health"', '"/api/auth/login"', '"/webhooks/paperless"', '"/api/webhooks/paperless"'):
        assert not compiled_path.search(exempt), f"Route {exempt} should be exempt from auth rule"
    # Protected routes MUST match
    for protected in ('"/documents"', '"/config"', '""', '"/tasks/{task_id}"'):
        assert compiled_path.search(protected), f"Route {protected} must be checked by auth rule"

    # Validate svelte-unsafe-raw-html regex against both safe repo code and unsafe regressions
    svelte_rule = rules_by_id["svelte-unsafe-raw-html"]
    match_re = re.compile(next(p["pattern-regex"] for p in svelte_rule["patterns"] if "pattern-regex" in p))
    not_re = re.compile(next(p["pattern-not-regex"] for p in svelte_rule["patterns"] if "pattern-not-regex" in p))

    # Unsafe directives MUST be flagged
    for bad in ("{@html doc.raw_text}", "{@html userInput}", "{@html renderMarkdown(x) + rawHtml}"):
        assert match_re.search(bad) and not not_re.search(bad), f"Expected unsafe Svelte directive to be flagged: {bad}"

    # Existing Svelte components in frontend/src must pass cleanly
    svelte_files = list((REPO_ROOT / "frontend" / "src").rglob("*.svelte"))
    assert svelte_files, "Expected Svelte components in frontend/src"
    for svelte_file in svelte_files:
        text = svelte_file.read_text(encoding="utf-8")
        for m in match_re.finditer(text):
            snippet = m.group(0)
            assert not_re.search(snippet), f"Unexpected unsafe raw HTML in {svelte_file}: {snippet}"

    # Validate sql-fstring-interpolation regex flags unsafe SQL interpolation
    sql_rule = rules_by_id["sql-fstring-interpolation"]
    sql_regexes = [
        re.compile(p["metavariable-regex"]["regex"])
        for p in sql_rule["patterns"]
        if isinstance(p, dict) and p.get("metavariable-regex", {}).get("metavariable") == "$QUERY"
    ]
    assert len(sql_regexes) == 2
    bad_sql = 'f"SELECT * FROM documents WHERE id = {doc_id}"'
    assert all(r.search(bad_sql) for r in sql_regexes)
    safe_clause_sql = 'f"SELECT * FROM tasks WHERE {where_sql} LIMIT %s"'
    assert not all(r.search(safe_clause_sql) for r in sql_regexes)


def test_security_s1_workflow_contains_all_required_jobs_and_controls() -> None:
    wf = _load_yaml(".github/workflows/security-s1.yml")
    triggers = _workflow_triggers(wf)

    assert "pull_request" in triggers
    assert "push" in triggers
    assert "main" in triggers["push"].get("branches", [])
    assert "schedule" in triggers and any("cron" in item for item in triggers["schedule"])

    jobs = wf.get("jobs", {})
    assert {"gitleaks", "semgrep", "osv-scanner", "trivy-fs-and-image"}.issubset(jobs.keys())

    # 1. Gitleaks job must be blocking with full history checkout
    gitleaks_steps = jobs["gitleaks"]["steps"]
    assert any(s.get("uses", "").startswith("actions/checkout@") and s.get("with", {}).get("fetch-depth") == 0 for s in gitleaks_steps)
    gitleaks_step = next(
        s for s in gitleaks_steps
        if "gitleaks" in s.get("uses", "") or "zricethezav/gitleaks" in s.get("run", "")
    )
    assert gitleaks_step.get("continue-on-error") is not True

    # 2. Semgrep job must have blocking custom rules + advisory community packs + SARIF upload
    semgrep_steps = jobs["semgrep"]["steps"]
    blocking_custom = [
        s for s in semgrep_steps
        if ".semgrep/family-brain.yml" in s.get("run", "")
        and "p/python" not in s.get("run", "")
    ]
    assert blocking_custom, "Semgrep job must include a dedicated step for .semgrep/family-brain.yml"
    assert blocking_custom[0].get("continue-on-error") is not True

    advisory_packs = [
        s for s in semgrep_steps
        if all(pack in s.get("run", "") for pack in ("p/python", "p/fastapi", "p/typescript", "p/owasp-top-ten", ".semgrep/family-brain.yml"))
    ]
    assert advisory_packs, "Semgrep job must run external packs plus custom rules"
    assert advisory_packs[0].get("continue-on-error") is True
    assert any("github/codeql-action/upload-sarif" in s.get("uses", "") for s in semgrep_steps)

    # 3. OSV-Scanner job must target lockfiles & manifests via official osv-scanner image/action
    osv_steps = jobs["osv-scanner"]["steps"]
    osv_step = next(
        s for s in osv_steps
        if "osv-scanner" in s.get("uses", "") or "osv-scanner" in s.get("run", "")
    )
    scan_args = osv_step.get("with", {}).get("scan-args", "") or osv_step.get("run", "")
    assert "requirements.lock" in scan_args
    assert "frontend/package-lock.json" in scan_args
    assert "--recursive" in scan_args or "pyproject.toml" in scan_args

    # 4. Trivy job must scan filesystem, Dockerfile, image, and emit CycloneDX SBOM artifact
    trivy_steps = jobs["trivy-fs-and-image"]["steps"]
    trivy_uses = [s for s in trivy_steps if "aquasecurity/trivy-action" in s.get("uses", "")]
    scan_types = {s.get("with", {}).get("scan-type") for s in trivy_uses}
    assert {"fs", "config", "image"}.issubset(scan_types)
    assert any(s.get("with", {}).get("format") == "cyclonedx" for s in trivy_uses)
    assert any("actions/upload-artifact" in s.get("uses", "") for s in trivy_steps)


def test_codeql_workflow_covers_python_and_javascript_typescript() -> None:
    wf = _load_yaml(".github/workflows/codeql.yml")
    triggers = _workflow_triggers(wf)

    assert "pull_request" in triggers
    assert "push" in triggers
    assert "main" in triggers["push"].get("branches", [])
    assert "schedule" in triggers and any("cron" in item for item in triggers["schedule"])

    analyze = wf["jobs"]["analyze"]
    languages = analyze["strategy"]["matrix"]["language"]
    assert "python" in languages
    assert "javascript-typescript" in languages

    steps = analyze["steps"]
    assert any("github/codeql-action/init@" in s.get("uses", "") for s in steps)
    assert any("github/codeql-action/analyze@" in s.get("uses", "") for s in steps)
    assert analyze.get("permissions", {}).get("security-events") == "write"


def test_requirements_lock_is_clean_deterministic_and_cross_platform() -> None:
    lock_path = REPO_ROOT / "requirements.lock"
    assert lock_path.is_file(), "requirements.lock must exist"

    raw_lines = lock_path.read_text(encoding="utf-8").splitlines()
    entries = [line.strip() for line in raw_lines if line.strip() and not line.strip().startswith("#")]
    assert len(entries) >= 20, "requirements.lock should contain pinned runtime & transitive deps"

    # Deterministic alphabetical sort (case-insensitive) and no duplicates
    assert entries == sorted(entries, key=str.lower), "requirements.lock must be deterministically sorted"
    assert len(entries) == len(set(entries)), "requirements.lock must not contain duplicates"

    pin_re = re.compile(r"^[A-Za-z0-9._-]+==[^\s]+$")
    pkg_names: set[str] = set()
    for entry in entries:
        assert not entry.startswith("-e "), f"Editable requirement must not appear in requirements.lock: {entry}"
        assert pin_re.match(entry), f"Requirement must be strictly pinned (name==version): {entry}"
        name = entry.split("==", 1)[0].lower().replace("_", "-")
        pkg_names.add(name)

    # Excluded local/Windows-only packages
    assert "family-brain" not in pkg_names
    assert "pywin32" not in pkg_names

    # Core runtime dependencies from pyproject.toml must be present
    required_core = {
        "alembic",
        "boto3",
        "fastapi",
        "httpx",
        "mcp",
        "openai",
        "pgvector",
        "psycopg",
        "pydantic-settings",
        "pymupdf",
        "pymupdf4llm",
        "python-multipart",
        "sqlalchemy",
        "uvicorn",
    }
    missing = required_core - pkg_names
    assert not missing, f"Core runtime packages missing from requirements.lock: {sorted(missing)}"
