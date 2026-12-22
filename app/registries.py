"""Extensible plugin registries (`ToolRegistry` & `JobRegistry`) for multi-workspace scaling.

New workspaces (Research, Health, Finance, Connectors) register their LLM tools and
background worker job handlers here instead of growing monolithic `if/elif` dispatchers
in `chat.py`, `llm.py`, and `worker.py`.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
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


tool_registry = ToolRegistry()
job_registry = JobRegistry()
