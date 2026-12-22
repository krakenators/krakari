"""Zero-dependency Prometheus metrics exposition & structured JSON logging for Family Brain.

Exposes thread-safe counters and histograms in Prometheus text exposition format
(`text/plain; version=0.0.4`) without pulling in heavy external dependencies,
plus a JSON log formatter with automatic secret-key redaction.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

PROMETHEUS_CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"

HTTP_DURATION_BUCKETS: tuple[float, ...] = (
    0.01,
    0.025,
    0.05,
    0.1,
    0.25,
    0.5,
    1.0,
    2.5,
    5.0,
    10.0,
)

LLM_DURATION_BUCKETS: tuple[float, ...] = (
    0.25,
    0.5,
    1.0,
    2.5,
    5.0,
    10.0,
    20.0,
    45.0,
    90.0,
)

# Approximate USD per 1M tokens (input, output) for cost visibility dashboards.
# Override or extend at runtime via `LLM_PRICING_JSON='{"model": [in, out]}'`.
# Local models (ollama/vllm/nomic) default to $0.00.
_MODEL_PRICING_PER_1M: dict[str, tuple[float, float]] = {
    "gpt-4o-mini": (0.15, 0.60),
    "gpt-4o": (2.50, 10.00),
    "gpt-4.1-mini": (0.40, 1.60),
    "gpt-4.1": (2.00, 8.00),
    "gpt-4.1-nano": (0.10, 0.40),
    "gemini-3.5-flash": (1.50, 9.00),
    "gemini-3.5-pro": (2.50, 15.00),
    "gemini-3.0-flash": (0.50, 3.00),
    "gemini-2.5-flash-lite": (0.10, 0.40),
    "gemini-2.5-flash": (0.15, 0.60),
    "gemini-2.0-flash": (0.10, 0.40),
    "gemini-2.5-pro": (1.25, 10.00),
    "claude-3-5-sonnet": (3.00, 15.00),
    "claude-3-5-haiku": (0.80, 4.00),
    "claude-sonnet-4": (3.00, 15.00),
}

_UUID_SEGMENT_RE = re.compile(
    r"/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}(?=/|$)"
)
_NUMERIC_SEGMENT_RE = re.compile(r"/\d+(?=/|$)")

_SENSITIVE_KEY_TOKENS: tuple[str, ...] = (
    "password",
    "passwd",
    "secret",
    "token",
    "api_key",
    "apikey",
    "authorization",
    "cookie",
    "credential",
    "private_key",
)


def _escape_label_value(value: Any) -> str:
    text = str(value)
    return text.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def _format_labels(labels: tuple[tuple[str, str], ...]) -> str:
    if not labels:
        return ""
    pairs = ",".join(f'{k}="{_escape_label_value(v)}"' for k, v in labels)
    return "{" + pairs + "}"


def _format_number(value: float | int) -> str:
    if isinstance(value, int):
        return str(value)
    if value == int(value) and abs(value) < 1e15:
        # Preserve float precision for very small non-zero numbers; render whole floats cleanly
        if value == 0.0:
            return "0"
    return f"{value:.12g}"


class _CounterMetric:
    def __init__(self, name: str, help_text: str, label_names: tuple[str, ...] = ()) -> None:
        self.name = name
        self.help_text = help_text
        self.label_names = label_names
        self._values: dict[tuple[tuple[str, str], ...], float] = {}
        if not label_names:
            self._values[()] = 0.0

    def inc(self, amount: float = 1.0, **labels: Any) -> None:
        if amount < 0:
            raise ValueError("Counter increment must be non-negative")
        key = tuple((name, str(labels.get(name, ""))) for name in self.label_names)
        self._values[key] = self._values.get(key, 0.0) + float(amount)

    def get(self, **labels: Any) -> float:
        key = tuple((name, str(labels.get(name, ""))) for name in self.label_names)
        return self._values.get(key, 0.0)

    def reset(self) -> None:
        self._values.clear()
        if not self.label_names:
            self._values[()] = 0.0

    def render(self) -> list[str]:
        lines = [
            f"# HELP {self.name} {self.help_text}",
            f"# TYPE {self.name} counter",
        ]
        for key in sorted(self._values.keys()):
            val = self._values[key]
            lines.append(f"{self.name}{_format_labels(key)} {_format_number(val)}")
        return lines


class _HistogramMetric:
    def __init__(
        self,
        name: str,
        help_text: str,
        label_names: tuple[str, ...] = (),
        buckets: tuple[float, ...] = HTTP_DURATION_BUCKETS,
    ) -> None:
        self.name = name
        self.help_text = help_text
        self.label_names = label_names
        self.buckets = tuple(sorted(buckets))
        # key -> {"buckets": [count_per_le...], "inf": int, "sum": float, "count": int}
        self._series: dict[tuple[tuple[str, str], ...], dict[str, Any]] = {}

    def observe(self, value: float, **labels: Any) -> None:
        observed = max(0.0, float(value))
        key = tuple((name, str(labels.get(name, ""))) for name in self.label_names)
        entry = self._series.get(key)
        if entry is None:
            entry = {
                "buckets": [0 for _ in self.buckets],
                "inf": 0,
                "sum": 0.0,
                "count": 0,
            }
            self._series[key] = entry
        for idx, bound in enumerate(self.buckets):
            if observed <= bound:
                entry["buckets"][idx] += 1
        entry["inf"] += 1
        entry["sum"] += observed
        entry["count"] += 1

    def reset(self) -> None:
        self._series.clear()

    def render(self) -> list[str]:
        lines = [
            f"# HELP {self.name} {self.help_text}",
            f"# TYPE {self.name} histogram",
        ]
        for key in sorted(self._series.keys()):
            entry = self._series[key]
            for bound, count in zip(self.buckets, entry["buckets"], strict=True):
                bucket_labels = key + (("le", _format_number(bound)),)
                lines.append(f"{self.name}_bucket{_format_labels(bucket_labels)} {count}")
            inf_labels = key + (("le", "+Inf"),)
            lines.append(f"{self.name}_bucket{_format_labels(inf_labels)} {entry['inf']}")
            lines.append(f"{self.name}_sum{_format_labels(key)} {_format_number(entry['sum'])}")
            lines.append(f"{self.name}_count{_format_labels(key)} {entry['count']}")
        return lines


class MetricsRegistry:
    """Thread-safe registry for all Family Brain Prometheus metrics."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.http_requests_total = _CounterMetric(
            "family_brain_http_requests_total",
            "Total HTTP requests handled by Family Brain API.",
            ("method", "route", "status_class"),
        )
        self.http_request_duration_seconds = _HistogramMetric(
            "family_brain_http_request_duration_seconds",
            "HTTP request latency in seconds for Family Brain API.",
            ("method", "route"),
            buckets=HTTP_DURATION_BUCKETS,
        )
        self.auth_failures_total = _CounterMetric(
            "family_brain_auth_failures_total",
            "Total authentication, authorization, and rate-limit failures (401/403/429).",
            ("status_code",),
        )
        self.llm_calls_total = _CounterMetric(
            "family_brain_llm_calls_total",
            "Total LLM API calls by model, operation, and outcome status.",
            ("model", "operation", "status"),
        )
        self.llm_tokens_total = _CounterMetric(
            "family_brain_llm_tokens_total",
            "Total LLM input and output tokens consumed by model.",
            ("model", "direction"),
        )
        self.llm_estimated_cost_usd_total = _CounterMetric(
            "family_brain_llm_estimated_cost_usd_total",
            "Estimated cumulative LLM API spend in USD by model.",
            ("model",),
        )
        self.llm_request_duration_seconds = _HistogramMetric(
            "family_brain_llm_request_duration_seconds",
            "LLM API call latency in seconds by model and operation.",
            ("model", "operation"),
            buckets=LLM_DURATION_BUCKETS,
        )
        self.embedder_fallback_total = _CounterMetric(
            "family_brain_embedder_fallback_total",
            "Total times search degraded to FTS/trigram fallback due to embedder failure.",
            (),
        )
        self.mcp_calls_total = _CounterMetric(
            "family_brain_mcp_calls_total",
            "Total external MCP tool invocations by server, tool, and status.",
            ("server", "tool", "status"),
        )
        self.worker_jobs_total = _CounterMetric(
            "family_brain_worker_jobs_total",
            "Total background ingestion worker jobs by job_type and terminal/retry status.",
            ("job_type", "status"),
        )
        self.guardrail_events_total = _CounterMetric(
            "family_brain_guardrail_events_total",
            "Total runtime AI guardrail events by stage, action, and mode.",
            ("stage", "action", "mode"),
        )
        self._metrics: tuple[_CounterMetric | _HistogramMetric, ...] = (
            self.http_requests_total,
            self.http_request_duration_seconds,
            self.auth_failures_total,
            self.llm_calls_total,
            self.llm_tokens_total,
            self.llm_estimated_cost_usd_total,
            self.llm_request_duration_seconds,
            self.embedder_fallback_total,
            self.mcp_calls_total,
            self.worker_jobs_total,
            self.guardrail_events_total,
        )

    def reset(self) -> None:
        with self._lock:
            for metric in self._metrics:
                metric.reset()

    def record_http(self, method: str, route: str, status_code: int, duration_seconds: float) -> None:
        method_norm = (method or "UNKNOWN").upper()
        route_norm = route or "/unknown"
        status_int = int(status_code)
        status_class = f"{status_int // 100}xx" if 100 <= status_int <= 599 else "other"
        with self._lock:
            self.http_requests_total.inc(
                1.0,
                method=method_norm,
                route=route_norm,
                status_class=status_class,
            )
            self.http_request_duration_seconds.observe(
                duration_seconds,
                method=method_norm,
                route=route_norm,
            )
            if status_int in (401, 403, 429):
                self.auth_failures_total.inc(1.0, status_code=str(status_int))

    def record_auth_failure(self, status_code: int) -> None:
        with self._lock:
            self.auth_failures_total.inc(1.0, status_code=str(int(status_code)))

    def record_llm(
        self,
        model: str,
        operation: str,
        status: str = "ok",
        input_tokens: int = 0,
        output_tokens: int = 0,
        reasoning_tokens: int = 0,
        duration_seconds: float | None = None,
        estimated_cost_usd: float | None = None,
    ) -> float:
        model_norm = (model or "unknown").strip() or "unknown"
        op_norm = (operation or "chat").strip() or "chat"
        status_norm = (status or "ok").strip() or "ok"
        in_tok = max(0, int(input_tokens))
        out_tok = max(0, int(output_tokens))
        reason_tok = max(0, int(reasoning_tokens))
        # OpenAI-compatible APIs (including Gemini AI Studio) include reasoning_tokens in completion_tokens,
        # but guard against providers that report reasoning_tokens separately.
        billable_out_tok = max(out_tok, reason_tok)
        cost = (
            max(0.0, float(estimated_cost_usd))
            if estimated_cost_usd is not None
            else estimate_llm_cost_usd(model_norm, in_tok, billable_out_tok)
        )
        with self._lock:
            self.llm_calls_total.inc(1.0, model=model_norm, operation=op_norm, status=status_norm)
            if in_tok > 0:
                self.llm_tokens_total.inc(float(in_tok), model=model_norm, direction="input")
            if out_tok > 0:
                self.llm_tokens_total.inc(float(out_tok), model=model_norm, direction="output")
            if reason_tok > 0:
                self.llm_tokens_total.inc(float(reason_tok), model=model_norm, direction="reasoning")
            if cost > 0.0 or in_tok > 0 or billable_out_tok > 0:
                self.llm_estimated_cost_usd_total.inc(cost, model=model_norm)
            if duration_seconds is not None:
                self.llm_request_duration_seconds.observe(
                    max(0.0, float(duration_seconds)),
                    model=model_norm,
                    operation=op_norm,
                )
        return cost

    def record_guardrail(self, stage: str, action: str, mode: str) -> None:
        with self._lock:
            self.guardrail_events_total.inc(
                1.0,
                stage=(stage or "unknown").strip() or "unknown",
                action=(action or "unknown").strip() or "unknown",
                mode=(mode or "log_only").strip() or "log_only",
            )

    def record_embedder_fallback(self) -> None:
        with self._lock:
            self.embedder_fallback_total.inc(1.0)

    def record_mcp(self, server: str, tool: str, status: str = "ok") -> None:
        with self._lock:
            self.mcp_calls_total.inc(
                1.0,
                server=(server or "unknown").strip() or "unknown",
                tool=(tool or "unknown").strip() or "unknown",
                status=(status or "ok").strip() or "ok",
            )

    def record_worker_job(self, job_type: str, status: str) -> None:
        with self._lock:
            self.worker_jobs_total.inc(
                1.0,
                job_type=(job_type or "process_document").strip() or "process_document",
                status=(status or "unknown").strip() or "unknown",
            )

    def render_prometheus(self) -> str:
        with self._lock:
            blocks = ["\n".join(metric.render()) for metric in self._metrics]
        return "\n\n".join(blocks) + "\n"


REGISTRY = MetricsRegistry()


def reset_metrics() -> None:
    """Reset all in-memory Prometheus counters and histograms (intended for tests)."""
    REGISTRY.reset()


def _effective_pricing_table() -> dict[str, tuple[float, float]]:
    table = dict(_MODEL_PRICING_PER_1M)
    raw = os.environ.get("LLM_PRICING_JSON", "").strip()
    if raw:
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                for key, val in parsed.items():
                    if (
                        isinstance(key, str)
                        and isinstance(val, (list, tuple))
                        and len(val) == 2
                    ):
                        table[key.strip().lower()] = (float(val[0]), float(val[1]))
        except Exception:
            pass
    return table


def extract_usage_tokens(usage: Any) -> tuple[int, int, int]:
    """Extract (input_tokens, output_tokens, reasoning_tokens) from OpenAI/Gemini usage objects."""
    if usage is None:
        return 0, 0, 0
    if isinstance(usage, dict):
        in_tok = int(usage.get("prompt_tokens") or usage.get("input_tokens") or 0)
        out_tok = int(usage.get("completion_tokens") or usage.get("output_tokens") or 0)
        details = usage.get("completion_tokens_details") or {}
        reason_tok = int(details.get("reasoning_tokens") or 0) if isinstance(details, dict) else 0
        return max(0, in_tok), max(0, out_tok), max(0, reason_tok)

    in_tok = int(getattr(usage, "prompt_tokens", None) or getattr(usage, "input_tokens", None) or 0)
    out_tok = int(getattr(usage, "completion_tokens", None) or getattr(usage, "output_tokens", None) or 0)
    details = getattr(usage, "completion_tokens_details", None)
    reason_tok = 0
    if isinstance(details, dict):
        reason_tok = int(details.get("reasoning_tokens") or 0)
    elif details is not None:
        reason_tok = int(getattr(details, "reasoning_tokens", None) or 0)
    return max(0, in_tok), max(0, out_tok), max(0, reason_tok)


def estimate_llm_cost_usd(model: str, input_tokens: int = 0, output_tokens: int = 0) -> float:
    """Estimate USD spend from token counts using an approximate per-1M pricing table."""
    normalized = (model or "").strip().lower()
    # Strip provider prefixes such as "openai/gpt-4o-mini" or "google/gemini-3.5-flash"
    if "/" in normalized:
        normalized = normalized.rsplit("/", 1)[-1]

    pricing = _effective_pricing_table()
    rates: tuple[float, float] | None = pricing.get(normalized)
    if rates is None:
        for prefix in sorted(pricing.keys(), key=len, reverse=True):
            if normalized.startswith(prefix):
                rates = pricing[prefix]
                break
    if rates is None:
        return 0.0

    input_rate, output_rate = rates
    return round(
        (max(0, int(input_tokens)) / 1_000_000.0) * input_rate
        + (max(0, int(output_tokens)) / 1_000_000.0) * output_rate,
        8,
    )


def normalize_route_path(request: Any) -> str:
    """Resolve a bounded-cardinality route template for Prometheus labels."""
    scope = getattr(request, "scope", None) or {}
    route = scope.get("route")
    route_path = getattr(route, "path", None)
    if isinstance(route_path, str) and route_path:
        if route_path == "/{full_path:path}":
            raw_path = getattr(getattr(request, "url", None), "path", "") or ""
            if raw_path == "/api" or raw_path.startswith("/api/"):
                return "/api/{unmatched}"
            return "/{spa}"
        return route_path

    raw_path = getattr(getattr(request, "url", None), "path", "/unknown") or "/unknown"
    sanitized = _UUID_SEGMENT_RE.sub("/{id}", raw_path)
    sanitized = _NUMERIC_SEGMENT_RE.sub("/{id}", sanitized)
    return sanitized


def record_http_metrics(
    method: str,
    route: str,
    status_code: int,
    duration_seconds: float,
) -> None:
    """Record HTTP request count, latency histogram, and auth failure counters."""
    REGISTRY.record_http(method, route, status_code, duration_seconds)


async def observability_http_middleware(request: Any, call_next: Any) -> Any:
    """Lightweight FastAPI HTTP middleware capturing latency, status class, and auth failures."""
    start = time.perf_counter()
    status_code = 500
    try:
        response = await call_next(request)
        status_code = getattr(response, "status_code", 500)
        return response
    finally:
        duration = time.perf_counter() - start
        route = normalize_route_path(request)
        method = getattr(request, "method", "UNKNOWN")
        record_http_metrics(method=method, route=route, status_code=status_code, duration_seconds=duration)


def record_auth_failure(status_code: int) -> None:
    REGISTRY.record_auth_failure(status_code)


def record_llm_call(
    model: str,
    operation: str,
    status: str = "ok",
    input_tokens: int = 0,
    output_tokens: int = 0,
    reasoning_tokens: int = 0,
    duration_seconds: float | None = None,
    estimated_cost_usd: float | None = None,
) -> float:
    return REGISTRY.record_llm(
        model=model,
        operation=operation,
        status=status,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        reasoning_tokens=reasoning_tokens,
        duration_seconds=duration_seconds,
        estimated_cost_usd=estimated_cost_usd,
    )


# Alias for callers preferring usage-oriented naming
record_llm_usage = record_llm_call


def record_embedder_fallback() -> None:
    REGISTRY.record_embedder_fallback()


def record_mcp_call(server: str, tool: str, status: str = "ok") -> None:
    REGISTRY.record_mcp(server=server, tool=tool, status=status)


def record_worker_job(job_type: str, status: str) -> None:
    REGISTRY.record_worker_job(job_type=job_type, status=status)


def record_guardrail_event(stage: str, action: str, mode: str) -> None:
    REGISTRY.record_guardrail(stage=stage, action=action, mode=mode)


def render_prometheus_metrics() -> str:
    return REGISTRY.render_prometheus()


def start_metrics_http_server(port: int, host: str = "0.0.0.0") -> ThreadingHTTPServer:
    """Start a lightweight background HTTP server exposing `/metrics` and `/health/live`."""

    class _MetricsHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            if path == "/metrics":
                body = render_prometheus_metrics().encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", PROMETHEUS_CONTENT_TYPE)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif path in ("/health/live", "/health"):
                body = b'{"status":"alive"}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_response(404)
                self.end_headers()

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

    server = ThreadingHTTPServer((host, int(port)), _MetricsHandler)
    thread = threading.Thread(target=server.serve_forever, name="metrics-http", daemon=True)
    thread.start()
    return server


# ---------------------------------------------------------------------------
# Structured JSON logging helpers (with secret redaction)
# ---------------------------------------------------------------------------


def _redact_value(key: str, value: Any) -> Any:
    lowered = key.lower()
    if any(token in lowered for token in _SENSITIVE_KEY_TOKENS):
        return "[REDACTED]"
    if isinstance(value, dict):
        return {str(k): _redact_value(str(k), v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_redact_value(key, item) for item in value]
    return value


class JsonLogFormatter(logging.Formatter):
    """Formats Python log records as single-line structured JSON."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        event_name = getattr(record, "structured_event", None)
        if event_name:
            payload["event"] = str(event_name)

        fields = getattr(record, "structured_fields", None)
        if isinstance(fields, dict):
            for k, v in fields.items():
                payload[str(k)] = _redact_value(str(k), v)

        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)

        return json.dumps(payload, default=str, separators=(",", ":"))


def configure_json_logging(
    level: int | str = logging.INFO,
    logger_name: str | None = None,
) -> logging.Logger:
    """Attach `JsonLogFormatter` to the target logger (or root logger) cleanly."""
    target = logging.getLogger(logger_name)
    target.setLevel(level)
    formatter = JsonLogFormatter()
    if target.handlers:
        for handler in target.handlers:
            handler.setFormatter(formatter)
    else:
        handler = logging.StreamHandler()
        handler.setFormatter(formatter)
        target.addHandler(handler)
    return target


def log_structured_event(
    event: str,
    *,
    level: int = logging.INFO,
    logger_name: str = "app.observability",
    message: str | None = None,
    **fields: Any,
) -> dict[str, Any]:
    """Emit a structured JSON-ready log event with automatic sensitive-field redaction."""
    sanitized_fields = {str(k): _redact_value(str(k), v) for k, v in fields.items()}
    log = logging.getLogger(logger_name)
    log.log(
        level,
        message or event,
        extra={
            "structured_event": event,
            "structured_fields": sanitized_fields,
        },
    )
    return {
        "event": event,
        "level": logging.getLevelName(level),
        "logger": logger_name,
        "message": message or event,
        **sanitized_fields,
    }
