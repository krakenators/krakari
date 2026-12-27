"""Extensible plugin registries (`ToolRegistry` & `JobRegistry`) for multi-workspace scaling.

New workspaces (Research, Health, Finance, Connectors) register their LLM tools and
background worker job handlers here instead of growing monolithic `if/elif` dispatchers
in `chat.py`, `llm.py`, and `worker.py`.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
import re
from typing import Any


@dataclass(frozen=True)
class ToolSpec:
    name: str
    schema: dict[str, Any]
    handler: Callable[[dict[str, Any], dict[str, Any]], Any]
    domain: str = "household"
    label: str = ""
    capture_only: bool = False
    prompt_snippet: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)


class ToolRegistry:
    """Registry of domain-scoped LLM function tools and execution handlers."""

    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec) -> None:
        self._tools[spec.name] = spec

    def unregister(self, name: str) -> None:
        self._tools.pop(name, None)

    def get(self, name: str) -> ToolSpec | None:
        return self._tools.get(name)

    def names(self) -> list[str]:
        return list(self._tools.keys())

    def list_schemas(
        self,
        *,
        allow_capture: bool = True,
        domains: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for spec in self._tools.values():
            if spec.capture_only and not allow_capture:
                continue
            if domains is not None and spec.domain not in domains:
                continue
            out.append(spec.schema)
        return out

    def tool_labels(self) -> dict[str, str]:
        return {name: spec.label for name, spec in self._tools.items() if spec.label}

    def system_prompt_snippets(self, *, domains: set[str] | None = None) -> str:
        snippets = [
            spec.prompt_snippet.strip()
            for spec in self._tools.values()
            if spec.prompt_snippet.strip() and (domains is None or spec.domain in domains)
        ]
        return "\n".join(snippets)

    def dispatch(self, name: str, args: dict[str, Any], ctx: dict[str, Any]) -> Any:
        spec = self._tools.get(name)
        if not spec:
            raise KeyError(f"Unknown registered tool: {name}")
        return spec.handler(args, ctx)


class JobRegistry:
    """Registry mapping `ingest_jobs.job_type` values to background worker handler callables."""

    def __init__(self) -> None:
        self._handlers: dict[str, Callable[[Any], Any]] = {}
        self._default_handler: Callable[[Any], Any] | None = None

    def register(self, job_type: str, handler: Callable[[Any], Any]) -> None:
        self._handlers[job_type] = handler

    def set_default(self, handler: Callable[[Any], Any]) -> None:
        self._default_handler = handler

    def get(self, job_type: str) -> Callable[[Any], Any] | None:
        return self._handlers.get(job_type) or self._default_handler

    def job_types(self) -> list[str]:
        return list(self._handlers.keys())

    def dispatch(self, job_type: str | None, document_id: Any) -> Any:
        key = (job_type or "process_document").strip()
        handler = self.get(key)
        if handler is None:
            raise KeyError(f"No worker handler registered for job_type='{key}'")
        return handler(document_id)


@dataclass
class CaptureContext:
    """Unified input payload passed to a registered `CaptureDomainSpec` handler."""

    domain: str
    visibility: str
    owner_user: str
    user_circles: list[str] | None = None
    classification: Any = None
    title: str | None = None
    caption: str | None = None
    text: str = ""
    category: str | None = None
    entities: list[str] | None = None
    tags: list[str] = field(default_factory=list)
    doc_date: Any = None
    attachments: list[dict[str, Any]] = field(default_factory=list)
    external_source: str | None = None
    external_id: str | None = None
    external_url: str | None = None
    priority: int = 2
    cleanup_attachments: bool = True
    notify_deal_matches: bool = True
    note_metadata: dict[str, Any] = field(default_factory=dict)
    progress_cb: Callable[[str, dict[str, Any]], None] | None = None
    note_ingester: Callable[..., Any] | None = None
    file_ingester: Callable[..., Any] | None = None


@dataclass
class CaptureOutcome:
    """Normalized result returned by a `CaptureDomainSpec` handler for chat or headless pipes."""

    domain: str
    visibility: str
    document_id: str | None = None
    title: str = ""
    summary: str = ""
    category: str = "household"
    chunks_created: int = 0
    events_created: int = 0
    attachments_queued: int = 0
    captures: list[dict[str, Any]] = field(default_factory=list)
    chat_markdown: str = ""
    chat_tool_calls: list[str] = field(default_factory=list)
    chat_metadata: dict[str, Any] = field(default_factory=dict)
    thread_title: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class CaptureDomainSpec:
    """Declarative workspace registration for classification, visibility policy, and ingestion."""

    domain: str
    label: str
    description: str
    policy_domain: str | None = None
    default_category: str | None = None
    explicit_categories: tuple[str, ...] = ()
    keyword_pattern: re.Pattern[str] | None = None
    keyword_reason: str = ""
    classifier_rules: tuple[str, ...] = ()
    handler: Callable[[CaptureContext], CaptureOutcome] | None = None
    chat_cta_markdown: str = ""


class CaptureDomainRegistry:
    """Registry unifying domain classification, visibility policies, and capture handlers.

    Adding a new domain (e.g. `health`, `finance`, `research`) requires registering one
    `CaptureDomainSpec` here — zero `if/elif` changes in `input_classifier.py`,
    `smart_capture.py`, `household.py`, or `gmail_sync.py`.
    """

    def __init__(self) -> None:
        self._specs: dict[str, CaptureDomainSpec] = {}
        self._handlers: dict[str, Callable[[CaptureContext], CaptureOutcome]] = {}
        self._default_handler: Callable[[CaptureContext], CaptureOutcome] | None = None

    def register(self, spec: CaptureDomainSpec) -> None:
        key = spec.domain.strip().lower()
        self._specs[key] = spec
        if spec.handler is not None:
            self._handlers[key] = spec.handler

    def register_handler(self, domain: str, handler: Callable[[CaptureContext], CaptureOutcome]) -> None:
        self._handlers[domain.strip().lower()] = handler

    def set_default_handler(self, handler: Callable[[CaptureContext], CaptureOutcome]) -> None:
        self._default_handler = handler

    def unregister(self, domain: str) -> None:
        key = domain.strip().lower()
        self._specs.pop(key, None)
        self._handlers.pop(key, None)

    def get(self, domain: str) -> CaptureDomainSpec | None:
        return self._specs.get(domain.strip().lower())

    def domains(self) -> list[str]:
        return list(self._specs.keys())

    def list_specs(self) -> list[CaptureDomainSpec]:
        return list(self._specs.values())

    def label_for(self, domain: str) -> str:
        spec = self.get(domain)
        return spec.label if spec else domain

    def policy_domain_for(self, domain: str) -> str:
        key = domain.strip().lower()
        spec = self._specs.get(key)
        if spec and spec.policy_domain:
            return spec.policy_domain.strip().lower()
        return key

    def match_explicit_category(self, category: str | None) -> CaptureDomainSpec | None:
        norm = (category or "").strip().lower()
        if not norm:
            return None
        for spec in self._specs.values():
            if norm in spec.explicit_categories:
                return spec
        return None

    def match_keyword(self, normalized_text: str) -> CaptureDomainSpec | None:
        if not normalized_text:
            return None
        for spec in self._specs.values():
            if spec.keyword_pattern is not None and spec.keyword_pattern.search(normalized_text):
                return spec
        return None

    def classifier_prompt_targets(self) -> str:
        return "\n".join(
            f"- `{spec.domain}` ({spec.label}): {spec.description}"
            for spec in self._specs.values()
        )

    def classifier_prompt_rules(self) -> str:
        rules: list[str] = []
        for spec in self._specs.values():
            for rule in spec.classifier_rules:
                cleaned = rule.strip()
                if cleaned:
                    rules.append(cleaned if cleaned.startswith("-") else f"- {cleaned}")
        return "\n".join(rules)

    def dispatch(self, domain: str, ctx: CaptureContext) -> CaptureOutcome:
        key = (domain or "household").strip().lower()
        handler = self._handlers.get(key) or self._default_handler
        if handler is None:
            raise KeyError(f"No capture handler registered for domain='{key}'")
        return handler(ctx)


tool_registry = ToolRegistry()
job_registry = JobRegistry()
capture_domain_registry = CaptureDomainRegistry()
