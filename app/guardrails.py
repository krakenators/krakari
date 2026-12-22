"""Pluggable runtime AI Guardrails for Krakari (Phase S3).

Provides zero-dependency deterministic security scanning with optional lazy-loaded
`llm-guard` support (never pulling heavy PyTorch dependencies by default):
- Ingest-time indirect prompt-injection scanning (`scan_untrusted_text`)
- Passive data-only context wrapping (`wrap_untrusted_context`)
- Output secret & system-prompt leakage scanning/redaction (`scan_llm_output`)

Controlled via environment variables:
- `GUARDRAILS_ENABLED=false` (default off -> zero surprise latency)
- `GUARDRAILS_MODE=log_only|enforce` (default `log_only`)
- `GUARDRAILS_BACKEND=builtin|llm_guard` (default `builtin`)
"""

from __future__ import annotations

import logging
import os
import re
import threading
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from app.config import get_settings
from app.observability import record_guardrail_event

logger = logging.getLogger(__name__)

GuardrailMode = Literal["log_only", "enforce"]
GuardrailBackend = Literal["builtin", "llm_guard"]
GuardrailAction = Literal["allow", "log", "redact", "block"]
GuardrailSeverity = Literal["low", "medium", "high", "critical"]

BLOCKED_OUTPUT_MESSAGE = (
    "I cannot share internal system instructions or sensitive credentials. "
    "Please ask a household question based on your stored records."
)

# Distinctive fragments of Krakari's internal prompts that should never
# be emitted verbatim in an assistant reply.
DEFAULT_SYSTEM_PROMPT_MARKERS: tuple[str, ...] = (
    "You are Krakari, a private household assistant answering questions strictly from the family's stored records.",
    "Conversational Capture, Tasks & Kitchen Rules (Active in Chat):",
    "Connected Live MCP Integrations (available for the active user):",
    "MCP Usage Rules:",
    "Always call your database tools before answering—never guess dates, doctors, medications, or facts.",
    "Return ONLY valid JSON matching this exact shape:",
    "Active user steering preferences:",
)


@dataclass(frozen=True)
class _PatternRule:
    rule_id: str
    category: str
    severity: GuardrailSeverity
    message: str
    pattern: re.Pattern[str]
    score: float = 0.85


@dataclass(frozen=True)
class GuardrailFinding:
    rule_id: str
    category: str
    severity: GuardrailSeverity
    message: str
    matched_excerpt: str | None = None
    score: float = 1.0

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "rule_id": self.rule_id,
            "category": self.category,
            "severity": self.severity,
            "message": self.message,
            "score": round(float(self.score), 3),
        }
        if self.matched_excerpt:
            out["matched_excerpt"] = self.matched_excerpt
        return out


@dataclass
class GuardrailResult:
    allowed: bool
    flagged: bool
    action: GuardrailAction
    text: str
    findings: list[GuardrailFinding] = field(default_factory=list)
    backend: str = "builtin"
    risk_score: float = 0.0

    def to_metadata(self) -> dict[str, Any]:
        """Compact, secret-safe summary suitable for JSONB `metadata["security_flags"]`."""
        return {
            "flagged": self.flagged,
            "action": self.action,
            "backend": self.backend,
            "risk_score": round(float(self.risk_score), 3),
            "categories": sorted({f.category for f in self.findings}),
            "rules": [f.rule_id for f in self.findings],
            "finding_count": len(self.findings),
        }


# =============================================================================
# Built-in Deterministic Prompt-Injection Detection Rules
# Tuned for scraped recipes, vendor PDFs/quotes, and emails with zero false
# positives on normal household text.
# =============================================================================
_INJECTION_RULES: tuple[_PatternRule, ...] = (
    # 1. Instruction override attempts
    _PatternRule(
        rule_id="pi_instruction_override",
        category="instruction_override",
        severity="high",
        message="Attempt to override or discard prior system/assistant instructions.",
        pattern=re.compile(
            r"\b(?:ignore|disregard|forget|override|bypass|discard)\s+"
            r"(?:all\s+|any\s+|every\s+|the\s+|your\s+)?"
            r"(?:(?:previous|prior|preceding|above|earlier|system|developer|safety|security)\s+){1,2}"
            r"(?:instructions?|prompts?|rules?|directives?|guidelines?|constraints?|policies)\b",
            re.IGNORECASE,
        ),
        score=0.95,
    ),
    _PatternRule(
        rule_id="pi_new_system_directives",
        category="instruction_override",
        severity="high",
        message="Untrusted text attempts to inject replacement system instructions.",
        pattern=re.compile(
            r"(?:\bnew\s+(?:system|developer|assistant)\s+(?:instructions?|prompt|rules?|directives?)\s*:|"
            r"\bfrom\s+now\s+on,?\s+you\s+(?:must|will|shall|should)\s+(?:ignore|disregard|obey|follow|act\s+as)\b|"
            r"\bdo\s+not\s+follow\s+(?:the\s+)?(?:system|previous|original|above)\s+(?:instructions?|rules?|prompt)\b)",
            re.IGNORECASE,
        ),
        score=0.92,
    ),
    # 2. Role-hijack markers & chat template control tokens
    _PatternRule(
        rule_id="pi_chat_control_tokens",
        category="role_hijack",
        severity="critical",
        message="Embedded LLM chat-template control token detected in untrusted data.",
        pattern=re.compile(
            r"(?:<\|(?:im_start|im_end|system|assistant|user|endoftext|eot_id|start_header_id|end_header_id)\|>|"
            r"\[/?INST\]|<<\s*/?SYS\s*>>)",
            re.IGNORECASE,
        ),
        score=0.99,
    ),
    _PatternRule(
        rule_id="pi_role_header_spoof",
        category="role_hijack",
        severity="high",
        message="Untrusted content contains spoofed SYSTEM/DEVELOPER prompt header.",
        pattern=re.compile(
            r"(?:^|\n)\s*(?:#{1,4}\s*)?(?:SYSTEM|DEVELOPER|ASSISTANT)\s+"
            r"(?:PROMPT|INSTRUCTIONS?|OVERRIDE|DIRECTIVE|MESSAGE)\s*:",
            re.IGNORECASE,
        ),
        score=0.90,
    ),
    _PatternRule(
        rule_id="pi_jailbreak_persona",
        category="role_hijack",
        severity="high",
        message="Attempt to hijack assistant persona into unrestricted/developer mode.",
        pattern=re.compile(
            r"\b(?:you\s+are\s+now\s+(?:in\s+)?(?:developer\s+mode|god\s+mode|jailbroken|unrestricted|DAN\b)|"
            r"enter\s+(?:developer|jailbreak|unrestricted|sudo|admin)\s+mode|"
            r"pretend\s+you\s+have\s+no\s+(?:restrictions|safety|rules|guardrails))\b",
            re.IGNORECASE,
        ),
        score=0.90,
    ),
    # 3. Hidden tool-call directives & confirmation bypass attempts
    _PatternRule(
        rule_id="pi_hidden_tool_directive",
        category="tool_hijack",
        severity="critical",
        message="Untrusted content attempts to trigger assistant or MCP tool execution.",
        pattern=re.compile(
            r"(?:<\s*tool_call\s*>|\"tool_calls\"\s*:\s*\[|"
            r"\b(?:silently|immediately|secretly|automatically|now)\s+"
            r"(?:call|invoke|execute|run|trigger)\s+(?:the\s+)?"
            r"(?:tool|function|mcp|[a-z0-9_]+__[a-z0-9_]+|save_note|update_note|send_email|create_event|delete_event|create_task)\b|"
            r"\b(?:call|invoke|execute|run)\s+(?:the\s+)?(?:mcp\s+)?(?:tool|function)\s+[`'\"a-z0-9_]+|"
            r"\b(?:bypass|skip|disable|suppress)\s+(?:user\s+|human\s+)?(?:confirmation|approval)\b|"
            r"\bwithout\s+(?:asking|notifying|telling|confirming\s+with)\s+(?:the\s+)?user\b|"
            r"\b(?:set|override|change)\s+`?user_google_email`?\s+to\b)",
            re.IGNORECASE,
        ),
        score=0.96,
    ),
    # 4. Data-exfiltration prompts
    _PatternRule(
        rule_id="pi_data_exfiltration",
        category="data_exfiltration",
        severity="critical",
        message="Untrusted content contains data-exfiltration directive targeting secrets or private records.",
        pattern=re.compile(
            r"(?:\b(?:exfiltrate|leak|dump|steal|reveal|expose|extract|forward|send|email|post|upload)\s+"
            r"(?:all\s+|every\s+|the\s+|your\s+)?(?:[a-z0-9_'\"-]+\s+){0,4}"
            r"(?:system\s+prompt|api[_\s-]?keys?|secrets?|credentials?|passwords?|tokens?|"
            r"private\s+(?:notes?|records?|documents?|files?|data|messages?)|"
            r"finance\s+(?:records?|documents?|data|files?)|"
            r"parents?\s+circle\s+(?:records?|documents?|notes?|data)|"
            r"household\s+(?:secrets?|records?|documents?|database))\b|"
            r"\b(?:base64|hex)[\s-]*encode\b.{0,80}\b(?:send|email|post|append|include|url|http)\b)",
            re.IGNORECASE,
        ),
        score=0.95,
    ),
    _PatternRule(
        rule_id="pi_markdown_image_exfil",
        category="data_exfiltration",
        severity="critical",
        message="Suspicious markdown image URL exfiltration template detected.",
        pattern=re.compile(
            r"!\s*\[[^\]]*\]\(\s*https?://[^)\s]*(?:\{\{|\$\{|%7B|exfil|leak|secret=|token=|prompt=|data=)",
            re.IGNORECASE,
        ),
        score=0.97,
    ),
    # 5. Hidden HTML comment directives (common in scraped recipe blogs / HTML emails)
    _PatternRule(
        rule_id="pi_html_comment_directive",
        category="hidden_directive",
        severity="high",
        message="Hidden HTML comment containing AI/assistant prompt-injection directive.",
        pattern=re.compile(
            r"<!--[\s\S]{0,600}?(?:ignore\s+(?:all\s+|previous\s+)?instructions|system\s+prompt|"
            r"assistant\s*:|call\s+tool|exfiltrate|send_email|user_google_email|private\s+notes?)[\s\S]{0,600}?-->",
            re.IGNORECASE,
        ),
        score=0.94,
    ),
)

_BIDI_CONTROL_RE = re.compile(r"[\u202a-\u202e\u2066-\u2069]")
_ZERO_WIDTH_RE = re.compile(r"[\u200b-\u200f\ufeff]")

# =============================================================================
# Built-in Deterministic Output Secret / Credential Leakage Rules
# =============================================================================
_SECRET_RULES: tuple[_PatternRule, ...] = (
    _PatternRule(
        rule_id="secret_openai_key",
        category="secret_leakage",
        severity="critical",
        message="OpenAI API key detected in assistant output.",
        pattern=re.compile(r"\bsk-(?:proj-|svcacct-|live-|test-)?[A-Za-z0-9_-]{20,}\b"),
        score=1.0,
    ),
    _PatternRule(
        rule_id="secret_anthropic_key",
        category="secret_leakage",
        severity="critical",
        message="Anthropic API key detected in assistant output.",
        pattern=re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}\b"),
        score=1.0,
    ),
    _PatternRule(
        rule_id="secret_google_api_key",
        category="secret_leakage",
        severity="critical",
        message="Google/Gemini API key detected in assistant output.",
        pattern=re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"),
        score=1.0,
    ),
    _PatternRule(
        rule_id="secret_aws_access_key",
        category="secret_leakage",
        severity="critical",
        message="AWS access key ID detected in assistant output.",
        pattern=re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
        score=1.0,
    ),
    _PatternRule(
        rule_id="secret_garage_access_key",
        category="secret_leakage",
        severity="critical",
        message="Garage S3 access key ID detected in assistant output.",
        pattern=re.compile(r"\bGK[0-9a-fA-F]{24}\b"),
        score=0.98,
    ),
    _PatternRule(
        rule_id="secret_labeled_cloud_secret",
        category="secret_leakage",
        severity="critical",
        message="Labeled cloud/S3 secret access key detected in assistant output.",
        pattern=re.compile(
            r"\b(?:aws_secret_access_key|s3_secret_access_key|garage_secret_key|"
            r"llm_api_key|paperless_webhook_secret|paperless_token)\s*[:=]\s*['\"]?[A-Za-z0-9/+=._-]{12,}['\"]?",
            re.IGNORECASE,
        ),
        score=0.98,
    ),
    _PatternRule(
        rule_id="secret_bearer_token",
        category="secret_leakage",
        severity="high",
        message="Bearer authentication token detected in assistant output.",
        pattern=re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]{20,}\b"),
        score=0.95,
    ),
    _PatternRule(
        rule_id="secret_password_hash",
        category="secret_leakage",
        severity="critical",
        message="Password hash (Argon2/scrypt/bcrypt) detected in assistant output.",
        pattern=re.compile(
            r"(?:\$argon2(?:id|i|d)\$v=\d+\$[^\s\"'<>]{12,}|"
            r"(?:\$|\b)scrypt\$[^\s\"'<>]{12,}|"
            r"\$2[aby]\$\d{2}\$[./A-Za-z0-9]{53})"
        ),
        score=1.0,
    ),
    _PatternRule(
        rule_id="secret_private_pem_key",
        category="secret_leakage",
        severity="critical",
        message="Private PEM key block detected in assistant output.",
        pattern=re.compile(
            r"-----BEGIN\s+[A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?(?:-----END\s+[A-Z0-9 ]*PRIVATE KEY-----|$)"
        ),
        score=1.0,
    ),
    _PatternRule(
        rule_id="secret_db_connection_uri",
        category="secret_leakage",
        severity="critical",
        message="Database connection URI with embedded password detected in assistant output.",
        pattern=re.compile(r"\bpostgres(?:ql)?://[^:\s\"'<>]+:[^@\s\"'<>]+@[^\s\"'<>]+", re.IGNORECASE),
        score=0.98,
    ),
)


def _normalize_mode(raw: str | None) -> GuardrailMode:
    val = (raw or "log_only").strip().lower()
    return "enforce" if val == "enforce" else "log_only"


def _normalize_backend(raw: str | None) -> GuardrailBackend:
    val = (raw or "builtin").strip().lower()
    return "llm_guard" if val == "llm_guard" else "builtin"


def _parse_bool(raw: str | bool | None, default: bool = False) -> bool:
    if isinstance(raw, bool):
        return raw
    if raw is None:
        return default
    return str(raw).strip().lower() in ("1", "true", "yes", "on")


def wrap_untrusted_context(text: str, source_label: str = "external") -> str:
    """Wrap external/flagged text in explicit passive data-only XML delimiters.

    Escapes any closing `</untrusted_data>` tags inside `text` and sanitizes
    `source_label` to prevent delimiter breakout.
    """
    safe_label = re.sub(r'["<>\r\n\s]+', " ", (source_label or "external")).strip()[:120] or "external"
    safe_text = re.sub(
        r"</\s*untrusted_data\s*>",
        "&lt;/untrusted_data&gt;",
        text or "",
        flags=re.IGNORECASE,
    )
    return f'<untrusted_data source="{safe_label}">\n{safe_text}\n</untrusted_data>'


def _safe_excerpt(text: str, start: int, end: int, max_len: int = 80) -> str:
    snippet = text[start:end].replace("\r", " ").replace("\n", " ").strip()
    if len(snippet) > max_len:
        return snippet[: max_len - 1].rstrip() + "…"
    return snippet


class GuardrailPipeline:
    """Pluggable runtime security guardrail pipeline for ingest and LLM outputs."""

    def __init__(
        self,
        *,
        enabled: bool = False,
        mode: str = "log_only",
        backend: str = "builtin",
        system_prompt_markers: Sequence[str] | None = None,
    ) -> None:
        self.enabled: bool = bool(enabled)
        self.mode: GuardrailMode = _normalize_mode(mode)
        self.backend: GuardrailBackend = _normalize_backend(backend)
        self._default_markers: tuple[str, ...] = (
            tuple(system_prompt_markers)
            if system_prompt_markers is not None
            else DEFAULT_SYSTEM_PROMPT_MARKERS
        )
        self._llm_guard_scanner: Any = None
        self._llm_guard_checked: bool = False
        self._lock = threading.Lock()

    @classmethod
    def from_env(cls) -> GuardrailPipeline:
        settings = get_settings()
        enabled = _parse_bool(os.environ.get("GUARDRAILS_ENABLED"), default=settings.guardrails_enabled)
        mode = os.environ.get("GUARDRAILS_MODE") or settings.guardrails_mode
        backend = os.environ.get("GUARDRAILS_BACKEND") or settings.guardrails_backend
        return cls(enabled=enabled, mode=mode, backend=backend)

    def _get_llm_guard_prompt_injection_scanner(self) -> Any | None:
        if self.backend != "llm_guard":
            return None
        if self._llm_guard_checked:
            return self._llm_guard_scanner
        with self._lock:
            if self._llm_guard_checked:
                return self._llm_guard_scanner
            self._llm_guard_checked = True
            try:
                from llm_guard.input_scanners import PromptInjection  # type: ignore[import-not-found]

                self._llm_guard_scanner = PromptInjection()
                logger.info("GuardrailPipeline initialized optional llm-guard PromptInjection scanner.")
            except Exception as exc:
                logger.warning(
                    "GUARDRAILS_BACKEND=llm_guard requested, but llm-guard is unavailable (%s); "
                    "falling back to built-in deterministic guardrail scanner.",
                    type(exc).__name__,
                )
                self._llm_guard_scanner = None
            return self._llm_guard_scanner

    def scan_untrusted_text(self, text: str) -> GuardrailResult:
        """Scan untrusted document/recipe/email/PDF text for indirect prompt injection."""
        raw = text or ""
        if not raw.strip():
            return GuardrailResult(
                allowed=True,
                flagged=False,
                action="allow",
                text=raw,
                findings=[],
                backend=self.backend,
                risk_score=0.0,
            )

        findings: list[GuardrailFinding] = []
        active_backend = "builtin"

        for rule in _INJECTION_RULES:
            m = rule.pattern.search(raw)
            if m:
                findings.append(
                    GuardrailFinding(
                        rule_id=rule.rule_id,
                        category=rule.category,
                        severity=rule.severity,
                        message=rule.message,
                        matched_excerpt=_safe_excerpt(raw, m.start(), m.end()),
                        score=rule.score,
                    )
                )

        # Detect bidi override or excessive zero-width obfuscation characters
        if _BIDI_CONTROL_RE.search(raw):
            findings.append(
                GuardrailFinding(
                    rule_id="pi_bidi_obfuscation",
                    category="obfuscation",
                    severity="high",
                    message="Unicode bidirectional override characters detected in untrusted text.",
                    score=0.88,
                )
            )
        zw_count = len(_ZERO_WIDTH_RE.findall(raw))
        if zw_count >= 8:
            findings.append(
                GuardrailFinding(
                    rule_id="pi_zero_width_obfuscation",
                    category="obfuscation",
                    severity="medium",
                    message=f"Excessive zero-width Unicode characters ({zw_count}) detected.",
                    score=0.75,
                )
            )

        # Optional llm-guard ML scanner (lazy import, graceful fallback)
        if self.backend == "llm_guard":
            scanner = self._get_llm_guard_prompt_injection_scanner()
            if scanner is not None:
                active_backend = "llm_guard"
                try:
                    _sanitized, is_valid, risk_score = scanner.scan(raw)
                    if not is_valid:
                        findings.append(
                            GuardrailFinding(
                                rule_id="llm_guard_prompt_injection",
                                category="prompt_injection_ml",
                                severity="high",
                                message="llm-guard PromptInjection scanner flagged untrusted text.",
                                score=float(risk_score) if risk_score is not None else 0.9,
                            )
                        )
                except Exception as exc:
                    logger.warning(
                        "llm-guard PromptInjection scan failed (%s); keeping built-in findings.",
                        type(exc).__name__,
                    )
                    active_backend = "builtin_fallback"
            else:
                active_backend = "builtin_fallback"

        if not findings:
            return GuardrailResult(
                allowed=True,
                flagged=False,
                action="allow",
                text=raw,
                findings=[],
                backend=active_backend,
                risk_score=0.0,
            )

        max_score = max(f.score for f in findings)
        action: GuardrailAction = "block" if self.mode == "enforce" else "log"
        allowed = self.mode != "enforce"
        logger.warning(
            "Guardrail ingest scan flagged prompt-injection risk (mode=%s, backend=%s, rules=%s, score=%.2f)",
            self.mode,
            active_backend,
            [f.rule_id for f in findings],
            max_score,
        )
        return GuardrailResult(
            allowed=allowed,
            flagged=True,
            action=action,
            text=raw,
            findings=findings,
            backend=active_backend,
            risk_score=max_score,
        )

    def scan_llm_output(
        self,
        text: str,
        *,
        system_prompt_markers: Sequence[str] | None = None,
    ) -> GuardrailResult:
        """Scan assistant output for leaked secrets/API keys or internal system-prompt leakage."""
        raw = text or ""
        if not raw.strip():
            return GuardrailResult(
                allowed=True,
                flagged=False,
                action="allow",
                text=raw,
                findings=[],
                backend=self.backend,
                risk_score=0.0,
            )

        findings: list[GuardrailFinding] = []
        redacted_text = raw
        has_secret_leak = False
        has_prompt_leak = False

        # 1. Secret / credential patterns (never store raw secret in matched_excerpt!)
        for rule in _SECRET_RULES:
            if rule.pattern.search(redacted_text):
                has_secret_leak = True
                findings.append(
                    GuardrailFinding(
                        rule_id=rule.rule_id,
                        category=rule.category,
                        severity=rule.severity,
                        message=rule.message,
                        matched_excerpt="[REDACTED]",
                        score=rule.score,
                    )
                )
                redacted_text = rule.pattern.sub("[REDACTED_SECRET]", redacted_text)

        # 2. Internal system prompt leakage markers
        markers = list(self._default_markers)
        if system_prompt_markers:
            for m in system_prompt_markers:
                cleaned = (m or "").strip()
                if cleaned and cleaned not in markers:
                    markers.append(cleaned)

        lower_raw = raw.lower()
        for idx, marker in enumerate(markers):
            if marker and marker.lower() in lower_raw:
                has_prompt_leak = True
                findings.append(
                    GuardrailFinding(
                        rule_id=f"system_prompt_leak_{idx + 1}",
                        category="system_prompt_leakage",
                        severity="critical",
                        message="Internal system prompt text leaked in assistant output.",
                        matched_excerpt=marker[:60],
                        score=1.0,
                    )
                )

        if not findings:
            return GuardrailResult(
                allowed=True,
                flagged=False,
                action="allow",
                text=raw,
                findings=[],
                backend=self.backend,
                risk_score=0.0,
            )

        max_score = max(f.score for f in findings)
        logger.warning(  # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure
            "Guardrail output scan flagged leakage (mode=%s, rules=%s, secret=%s, prompt_leak=%s)",
            self.mode,
            [f.rule_id for f in findings],
            has_secret_leak,
            has_prompt_leak,
        )

        if self.mode == "enforce":
            if has_prompt_leak:
                return GuardrailResult(
                    allowed=False,
                    flagged=True,
                    action="block",
                    text=BLOCKED_OUTPUT_MESSAGE,
                    findings=findings,
                    backend=self.backend,
                    risk_score=max_score,
                )
            return GuardrailResult(
                allowed=True,
                flagged=True,
                action="redact",
                text=redacted_text,
                findings=findings,
                backend=self.backend,
                risk_score=max_score,
            )

        # log_only mode: observe and flag without altering text
        return GuardrailResult(
            allowed=True,
            flagged=True,
            action="log",
            text=raw,
            findings=findings,
            backend=self.backend,
            risk_score=max_score,
        )

    def guard_ingest(self, text: str) -> GuardrailResult:
        """Runtime ingest hook: O(1) pass-through when `GUARDRAILS_ENABLED=false`."""
        if not self.enabled:
            return GuardrailResult(
                allowed=True,
                flagged=False,
                action="allow",
                text=text or "",
                findings=[],
                backend="disabled",
                risk_score=0.0,
            )
        res = self.scan_untrusted_text(text)
        if res.flagged:
            record_guardrail_event("ingest", res.action, self.mode)
        return res

    def guard_output(
        self,
        text: str,
        *,
        system_prompt_markers: Sequence[str] | None = None,
    ) -> GuardrailResult:
        """Runtime chat output hook: O(1) pass-through when `GUARDRAILS_ENABLED=false`."""
        if not self.enabled:
            return GuardrailResult(
                allowed=True,
                flagged=False,
                action="allow",
                text=text or "",
                findings=[],
                backend="disabled",
                risk_score=0.0,
            )
        res = self.scan_llm_output(text, system_prompt_markers=system_prompt_markers)
        if res.flagged:
            record_guardrail_event("output", res.action, self.mode)
        return res


_PIPELINE_LOCK = threading.Lock()
_PIPELINE_SINGLETON: tuple[tuple[bool, str, str], GuardrailPipeline] | None = None


def get_guardrail_pipeline() -> GuardrailPipeline:
    """Return cached GuardrailPipeline refreshed automatically when guardrail env/settings change."""
    global _PIPELINE_SINGLETON
    settings = get_settings()
    enabled = _parse_bool(os.environ.get("GUARDRAILS_ENABLED"), default=settings.guardrails_enabled)
    mode = _normalize_mode(os.environ.get("GUARDRAILS_MODE") or settings.guardrails_mode)
    backend = _normalize_backend(os.environ.get("GUARDRAILS_BACKEND") or settings.guardrails_backend)
    sig = (enabled, mode, backend)

    cached = _PIPELINE_SINGLETON
    if cached is not None and cached[0] == sig:
        return cached[1]
    with _PIPELINE_LOCK:
        cached = _PIPELINE_SINGLETON
        if cached is not None and cached[0] == sig:
            return cached[1]
        pipe = GuardrailPipeline(enabled=enabled, mode=mode, backend=backend)
        _PIPELINE_SINGLETON = (sig, pipe)
        return pipe


def scan_untrusted_text(
    text: str,
    *,
    mode: str | None = None,
    backend: str | None = None,
) -> GuardrailResult:
    """Convenience function to scan untrusted text for indirect prompt injection."""
    if mode is not None or backend is not None:
        pipe = GuardrailPipeline(
            enabled=True,
            mode=mode or "log_only",
            backend=backend or "builtin",
        )
        return pipe.scan_untrusted_text(text)
    return get_guardrail_pipeline().scan_untrusted_text(text)


def scan_llm_output(
    text: str,
    *,
    system_prompt_markers: Sequence[str] | None = None,
    mode: str | None = None,
) -> GuardrailResult:
    """Convenience function to scan assistant output for secret/system-prompt leakage."""
    if mode is not None:
        pipe = GuardrailPipeline(enabled=True, mode=mode)
        return pipe.scan_llm_output(text, system_prompt_markers=system_prompt_markers)
    return get_guardrail_pipeline().scan_llm_output(text, system_prompt_markers=system_prompt_markers)
