"""Generic, config-driven MCP Client Manager (Phase 2D).

Connects Family Brain to any remote MCP server over Streamable HTTP or SSE
(Google Calendar & Gmail, Home Assistant, custom homelab tools, etc.) with:
- Strict per-user & circle scoping (`household`, `personal`, `circle`)
- Read vs. Write safety rails (mutating tools require explicit user confirmation)
- JSON Schema normalization for Gemini / OpenAI function-calling compatibility
- Short-TTL tool caching and graceful degradation when external servers are offline
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import threading
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any, Literal
from urllib.parse import urlparse

from pydantic import BaseModel, Field

from app.config import get_settings
from app.observability import record_mcp_call

logger = logging.getLogger(__name__)

_ENV_VAR_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")

READ_ONLY_TOOL_PREFIXES: tuple[str, ...] = (
    "get_",
    "list_",
    "search_",
    "read_",
    "find_",
    "query_",
    "fetch_",
    "lookup_",
    "check_",
    "describe_",
    "show_",
    "view_",
    "count_",
    "status_",
)

ALLOWED_OAUTH_HOSTS: frozenset[str] = frozenset(
    {
        "accounts.google.com",
        "oauth2.googleapis.com",
        "login.microsoftonline.com",
        "github.com",
    }
)

CALENDAR_LIST_TOOL_NAMES: tuple[str, ...] = (
    "get_events",
    "list_events",
    "list_calendar_events",
    "get_calendar_events",
)


def _expand_env_vars(value: str) -> str:
    """Expand only `MCP_*` environment variables to prevent leaking DB/LLM/S3 secrets."""
    def _replace(match: re.Match[str]) -> str:
        var_name = match.group(1)
        if not var_name.startswith("MCP_"):
            logger.warning("Ignoring non-MCP env var expansion '${%s}' in MCP config", var_name)
            return ""
        return os.environ.get(var_name, "")

    return _ENV_VAR_RE.sub(_replace, value)


class MCPServerConfig(BaseModel):
    name: str = Field(..., pattern=r"^[a-z0-9_]{2,32}$")
    display_name: str | None = None
    url: str = Field(..., min_length=8)
    transport: Literal["streamable_http", "sse"] = "streamable_http"
    scope: Literal["household", "personal", "circle"] = "household"
    owner_user: str | None = None
    allowed_circles: list[str] = Field(default_factory=list)
    user_email: str | None = None
    default_args: dict[str, Any] = Field(default_factory=dict)
    locked_args: dict[str, Any] = Field(default_factory=dict)
    capabilities: list[str] = Field(default_factory=list)
    allowed_tools: list[str] = Field(default_factory=list)
    blocked_tools: list[str] = Field(default_factory=list)
    read_only_tools: list[str] = Field(default_factory=list)
    confirm_tools: list[str] = Field(default_factory=list)
    confirm_mutating: bool = True
    headers: dict[str, str] = Field(default_factory=dict)
    timeout_seconds: float | None = None
    enabled: bool = True

    @property
    def label(self) -> str:
        return (self.display_name or self.name.replace("_", " ").title()).strip()

    def resolved_url(self) -> str:
        return _expand_env_vars(self.url).strip()

    def resolved_headers(self) -> dict[str, str]:
        out: dict[str, str] = {}
        for k, v in (self.headers or {}).items():
            expanded = _expand_env_vars(str(v)).strip()
            if expanded:
                out[str(k)] = expanded
        return out

    def resolved_default_args(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for k, v in (self.default_args or {}).items():
            out[k] = _expand_env_vars(v) if isinstance(v, str) else v
        return out

    def resolved_locked_args(self) -> dict[str, Any]:
        """Arguments forcibly pinned on every tool call (cannot be overridden by LLM prompt injection)."""
        out: dict[str, Any] = {}
        if self.user_email:
            email = _expand_env_vars(self.user_email).strip()
            if email:
                out["user_google_email"] = email
        for k, v in (self.locked_args or {}).items():
            out[k] = _expand_env_vars(v) if isinstance(v, str) else v
        return out

    def is_visible_to(
        self,
        username: str | None,
        user_circles: list[str] | None = None,
    ) -> bool:
        """Strict blast-radius visibility gate for per-user & circle credential isolation."""
        if not self.enabled:
            return False
        if self.scope == "household":
            return True
        if self.scope == "personal":
            if not username or not self.owner_user:
                return False
            return username.strip().lower() == self.owner_user.strip().lower()
        if self.scope == "circle":
            circles = {c.strip().lower() for c in (user_circles or []) if str(c).strip()}
            required = {c.strip().lower() for c in (self.allowed_circles or []) if str(c).strip()}
            return bool(circles & required)
        return False

    def allows_tool(self, raw_tool_name: str) -> bool:
        low = raw_tool_name.strip().lower()
        blocked = {t.strip().lower() for t in self.blocked_tools}
        if low in blocked:
            return False
        if self.allowed_tools:
            allowed = {t.strip().lower() for t in self.allowed_tools}
            return low in allowed
        return True

    def requires_confirmation(self, raw_tool_name: str) -> bool:
        """Default-confirm safety rail: only explicitly allowlisted read-only tools execute without approval."""
        low = raw_tool_name.strip().lower()
        explicit_confirm = {t.strip().lower() for t in self.confirm_tools}
        if low in explicit_confirm:
            return True
        explicit_read = {t.strip().lower() for t in self.read_only_tools}
        if low in explicit_read:
            return False
        if self.confirm_mutating:
            return not any(low.startswith(pref) for pref in READ_ONLY_TOOL_PREFIXES)
        return False


@dataclass
class DiscoveredMCPTool:
    server_name: str
    server_label: str
    raw_name: str
    namespaced_name: str
    description: str
    input_schema: dict[str, Any]
    requires_confirmation: bool


@dataclass
class _ServerCacheEntry:
    tools: list[DiscoveredMCPTool] = field(default_factory=list)
    fetched_at: float = 0.0
    status: str = "uninitialized"  # connected | offline | error | disabled
    last_error: str | None = None
    last_checked_at: str | None = None


def sanitize_json_schema_for_llm(schema: Any) -> dict[str, Any]:
    """Normalize MCP tool inputSchema for strict OpenAI/Gemini function-calling schemas."""
    if not isinstance(schema, dict):
        return {"type": "object", "properties": {}}

    defs = schema.get("$defs") or schema.get("definitions") or {}

    def _clean(node: Any, depth: int = 0) -> Any:
        if depth > 12:
            return {"type": "string"}
        if not isinstance(node, dict):
            return node

        # Resolve local $ref if present
        if "$ref" in node and isinstance(node["$ref"], str):
            ref_name = node["$ref"].rsplit("/", 1)[-1]
            if ref_name in defs and isinstance(defs[ref_name], dict):
                return _clean(defs[ref_name], depth + 1)
            return {"type": "string"}

        # Flatten nullable anyOf/oneOf (e.g. [{"type": "string"}, {"type": "null"}])
        for union_key in ("anyOf", "oneOf"):
            if union_key in node and isinstance(node[union_key], list):
                non_null = [
                    opt for opt in node[union_key]
                    if not (isinstance(opt, dict) and opt.get("type") == "null")
                ]
                if len(non_null) == 1 and isinstance(non_null[0], dict):
                    merged = {k: v for k, v in node.items() if k != union_key}
                    merged.update(non_null[0])
                    return _clean(merged, depth + 1)

        out: dict[str, Any] = {}
        allowed_keys = {
            "type",
            "description",
            "enum",
            "items",
            "properties",
            "required",
            "default",
        }
        for k, v in node.items():
            if k not in allowed_keys:
                continue
            if k == "properties" and isinstance(v, dict):
                out["properties"] = {str(pk): _clean(pv, depth + 1) for pk, pv in v.items()}
            elif k == "items":
                out["items"] = _clean(v, depth + 1)
            elif k == "required" and isinstance(v, list):
                out["required"] = [str(r) for r in v]
            else:
                out[k] = v

        if out.get("type") == "object" and "properties" not in out:
            out["properties"] = {}
        if out.get("type") == "array" and "items" not in out:
            out["items"] = {"type": "string"}
        return out

    cleaned = _clean(schema)
    if not isinstance(cleaned, dict):
        return {"type": "object", "properties": {}}
    cleaned.setdefault("type", "object")
    if cleaned.get("type") == "object":
        cleaned.setdefault("properties", {})
    return cleaned


def _format_mcp_call_result(result: Any) -> dict[str, Any]:
    """Normalize MCP CallToolResult across mcp 1.x and 2.x into clean JSON-serializable output."""
    is_error = bool(getattr(result, "isError", False))
    structured = getattr(result, "structuredContent", None)
    text_parts: list[str] = []
    other_blocks: list[dict[str, Any]] = []

    for block in getattr(result, "content", None) or []:
        btype = getattr(block, "type", None) or (block.get("type") if isinstance(block, dict) else None)
        if btype == "text":
            txt = getattr(block, "text", None) if not isinstance(block, dict) else block.get("text")
            if txt is not None:
                text_parts.append(str(txt))
        elif hasattr(block, "model_dump"):
            other_blocks.append(block.model_dump(mode="json"))
        elif isinstance(block, dict):
            other_blocks.append(block)
        else:
            text_parts.append(str(block))

    joined_text = "\n".join(text_parts).strip()
    parsed_json: Any = None
    if structured is not None:
        parsed_json = structured
    elif joined_text and joined_text[0] in ("{", "["):
        try:
            parsed_json = json.loads(joined_text)
        except json.JSONDecodeError:
            parsed_json = None

    # Detect OAuth consent prompt URLs only from allowlisted OAuth providers (prevents phishing amplification)
    needs_auth = False
    auth_url: str | None = None
    if joined_text:
        low = joined_text.lower()
        if ("oauth" in low or "authorize" in low or "authentication required" in low) and "https://" in low:
            for url_match in re.finditer(r"https://[^\s\)\"'>]+", joined_text):
                candidate = url_match.group(0)
                host = (urlparse(candidate).hostname or "").lower()
                if host in ALLOWED_OAUTH_HOSTS:
                    needs_auth = True
                    auth_url = candidate
                    break

    payload: dict[str, Any] = {
        "ok": not is_error,
        "is_error": is_error,
    }
    if parsed_json is not None:
        payload["data"] = parsed_json
    if joined_text:
        # Keep response bounded so giant emails don't blow up LLM context
        payload["text"] = joined_text[:14000]
    if other_blocks:
        payload["blocks"] = other_blocks[:10]
    if needs_auth:
        payload["needs_auth"] = True
        if auth_url:
            payload["auth_url"] = auth_url
    return payload


class _BackgroundAsyncLoop:
    """Dedicated daemon event-loop thread so sync callers can invoke async MCP safely."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None

    def _ensure_started(self) -> asyncio.AbstractEventLoop:
        if self._loop is not None and self._loop.is_running():
            return self._loop
        with self._lock:
            if self._loop is not None and self._loop.is_running():
                return self._loop
            ready = threading.Event()
            loop_holder: list[asyncio.AbstractEventLoop] = []

            def _runner() -> None:
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
                loop_holder.append(loop)
                ready.set()
                loop.run_forever()

            t = threading.Thread(target=_runner, name="family-brain-mcp-loop", daemon=True)
            t.start()
            ready.wait(timeout=5.0)
            self._loop = loop_holder[0]
            self._thread = t
            return self._loop

    def run(self, coro: Any, timeout: float = 20.0) -> Any:
        loop = self._ensure_started()
        fut = asyncio.run_coroutine_threadsafe(coro, loop)
        try:
            return fut.result(timeout=timeout)
        except Exception:
            fut.cancel()
            raise


@asynccontextmanager
async def _open_mcp_session(server: MCPServerConfig, timeout: float):
    """Open an initialized MCP ClientSession over Streamable HTTP or SSE (mcp 1.x & 2.x compatible)."""
    from mcp import ClientSession

    url = server.resolved_url()
    headers = server.resolved_headers()

    if server.transport == "sse":
        from mcp.client.sse import sse_client

        async with sse_client(url, headers=headers or None, timeout=timeout) as streams:
            read_stream, write_stream = streams[0], streams[1]
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                yield session
        return

    # Streamable HTTP (default MCP standard transport)
    import mcp.client.streamable_http as sh

    if hasattr(sh, "streamable_http_client"):
        # mcp 2.x API
        http_client = None
        if hasattr(sh, "create_mcp_http_client"):
            timeout_obj = None
            try:
                import httpx2  # type: ignore[import-not-found]

                timeout_obj = httpx2.Timeout(timeout, read=max(timeout, 30.0))
            except ImportError:
                import httpx

                timeout_obj = httpx.Timeout(timeout, read=max(timeout, 30.0))
            try:
                http_client = sh.create_mcp_http_client(
                    headers=headers or None,
                    timeout=timeout_obj,
                )
            except Exception:
                http_client = sh.create_mcp_http_client(headers=headers or None)
        try:
            async with sh.streamable_http_client(url, http_client=http_client) as streams:
                read_stream, write_stream = streams[0], streams[1]
                async with ClientSession(read_stream, write_stream) as session:
                    await session.initialize()
                    yield session
        finally:
            if http_client is not None:
                await http_client.aclose()
    else:
        # mcp 1.x fallback API
        async with sh.streamablehttp_client(  # type: ignore[attr-defined]
            url,
            headers=headers or None,
            timeout=timeout,
        ) as streams:
            read_stream, write_stream = streams[0], streams[1]
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                yield session


def parse_mcp_servers_json(raw_json: str) -> list[MCPServerConfig]:
    cleaned = (raw_json or "").strip()
    if not cleaned or cleaned == "[]":
        return []
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError:
        logger.error("Invalid MCP_SERVERS_JSON; ignoring MCP configuration")
        return []
    if not isinstance(parsed, list):
        logger.error("MCP_SERVERS_JSON must be a JSON list; got %s", type(parsed).__name__)
        return []
    servers: list[MCPServerConfig] = []
    seen: set[str] = set()
    for item in parsed:
        if not isinstance(item, dict):
            continue
        try:
            cfg = MCPServerConfig.model_validate(item)
            if cfg.name in seen:
                logger.warning("Duplicate MCP server name '%s' ignored", cfg.name)
                continue
            seen.add(cfg.name)
            servers.append(cfg)
        except Exception as exc:
            logger.warning("Skipping invalid MCP server config entry: %s", exc)
    return servers


def _parse_calendar_events_from_result(
    payload: dict[str, Any],
    source_label: str,
) -> list[dict[str, Any]]:
    """Best-effort normalizer for Google Calendar / generic MCP calendar tool responses."""
    events: list[dict[str, Any]] = []
    data = payload.get("data")
    raw_items: list[Any] = []
    if isinstance(data, list):
        raw_items = data
    elif isinstance(data, dict):
        for key in ("events", "items", "results"):
            if isinstance(data.get(key), list):
                raw_items = data[key]
                break

    for item in raw_items:
        if not isinstance(item, dict):
            continue
        title = (item.get("summary") or item.get("title") or "").strip()
        if not title:
            continue
        start_val = item.get("start")
        end_val = item.get("end")
        if isinstance(start_val, dict):
            start_str = start_val.get("dateTime") or start_val.get("date") or ""
            all_day = "date" in start_val and "dateTime" not in start_val
        else:
            start_str = str(start_val or "")
            all_day = len(start_str) == 10
        if isinstance(end_val, dict):
            end_str = end_val.get("dateTime") or end_val.get("date") or ""
        else:
            end_str = str(end_val or "")

        events.append(
            {
                "title": title,
                "start": start_str,
                "end": end_str or None,
                "all_day": all_day,
                "location": item.get("location") or None,
                "source": source_label,
                "html_link": item.get("htmlLink") or item.get("url") or None,
            }
        )

    if events:
        return events[:8]

    # Fallback parser for human-formatted text responses (e.g. google_workspace_mcp bullet lines)
    text = (payload.get("text") or "").strip()
    if not text or payload.get("needs_auth"):
        return []
    line_re = re.compile(
        r'^[-*•]\s*"?(?P<title>[^"(]+?)"?\s*\(Starts:\s*(?P<start>[^,)]+)(?:,\s*Ends:\s*(?P<end>[^)]+))?\)',
        re.IGNORECASE,
    )
    for line in text.splitlines():
        m = line_re.match(line.strip())
        if m:
            st = m.group("start").strip()
            events.append(
                {
                    "title": m.group("title").strip(),
                    "start": st,
                    "end": (m.group("end") or "").strip() or None,
                    "all_day": len(st) <= 10,
                    "location": None,
                    "source": source_label,
                    "html_link": None,
                }
            )
    return events[:8]


class MCPClientManager:
    """Thread-safe, per-user scoped MCP client manager with short-TTL discovery caching."""

    def __init__(self, servers: list[MCPServerConfig] | None = None) -> None:
        self._explicit_servers = servers
        self._raw_config_snapshot: str | None = None
        self._servers: list[MCPServerConfig] = list(servers or [])
        self._cache: dict[str, _ServerCacheEntry] = {}
        self._briefing_cache: dict[str, tuple[float, list[dict[str, Any]]]] = {}
        self._lock = threading.Lock()
        self._loop = _BackgroundAsyncLoop()

    def _get_servers(self) -> list[MCPServerConfig]:
        if self._explicit_servers is not None:
            return self._explicit_servers
        settings = get_settings()
        raw = settings.mcp_servers_json or "[]"
        if raw != self._raw_config_snapshot:
            with self._lock:
                if raw != self._raw_config_snapshot:
                    self._servers = parse_mcp_servers_json(raw)
                    self._raw_config_snapshot = raw
                    self._cache.clear()
                    self._briefing_cache.clear()
        return self._servers

    def get_server(self, name: str) -> MCPServerConfig | None:
        for srv in self._get_servers():
            if srv.name == name:
                return srv
        return None

    def get_visible_servers(
        self,
        username: str | None,
        user_circles: list[str] | None = None,
    ) -> list[MCPServerConfig]:
        return [s for s in self._get_servers() if s.is_visible_to(username, user_circles)]

    def has_configured_servers(self) -> bool:
        return any(s.enabled for s in self._get_servers())

    def discover_tools(
        self,
        server: MCPServerConfig,
        *,
        force_refresh: bool = False,
        timeout_override: float | None = None,
    ) -> list[DiscoveredMCPTool]:
        if not server.enabled:
            self._cache[server.name] = _ServerCacheEntry(
                tools=[],
                fetched_at=time.monotonic(),
                status="disabled",
                last_checked_at=datetime.now(timezone.utc).isoformat(),
            )
            return []

        settings = get_settings()
        ttl = max(10, int(settings.mcp_tool_cache_ttl_seconds))
        cached = self._cache.get(server.name)
        now_mono = time.monotonic()
        if not force_refresh and cached is not None and (now_mono - cached.fetched_at) < ttl:
            return cached.tools

        timeout = float(timeout_override or server.timeout_seconds or settings.mcp_request_timeout_seconds)

        async def _fetch() -> list[DiscoveredMCPTool]:
            async with _open_mcp_session(server, timeout=timeout) as session:
                res = await session.list_tools()
                discovered: list[DiscoveredMCPTool] = []
                for tool in getattr(res, "tools", None) or []:
                    raw_name = str(getattr(tool, "name", "") or "").strip()
                    if not raw_name or not server.allows_tool(raw_name):
                        continue
                    raw_desc = str(getattr(tool, "description", "") or "").strip()
                    raw_schema = getattr(tool, "inputSchema", None) or getattr(tool, "input_schema", None) or {}
                    clean_schema = sanitize_json_schema_for_llm(raw_schema)
                    req_confirm = server.requires_confirmation(raw_name)

                    desc_parts = [f"[{server.label}]"]
                    if raw_desc:
                        desc_parts.append(raw_desc)
                    if server.user_email:
                        desc_parts.append(f"(Account: {server.user_email})")
                    if req_confirm:
                        desc_parts.append("REQUIRES USER CONFIRMATION before executing.")

                    discovered.append(
                        DiscoveredMCPTool(
                            server_name=server.name,
                            server_label=server.label,
                            raw_name=raw_name,
                            namespaced_name=f"{server.name}__{raw_name}",
                            description=" ".join(desc_parts)[:1000],
                            input_schema=clean_schema,
                            requires_confirmation=req_confirm,
                        )
                    )
                return discovered

        checked_iso = datetime.now(timezone.utc).isoformat()
        try:
            tools = self._loop.run(_fetch(), timeout=timeout + 3.0)
            self._cache[server.name] = _ServerCacheEntry(
                tools=tools,
                fetched_at=now_mono,
                status="connected",
                last_error=None,
                last_checked_at=checked_iso,
            )
            return tools
        except Exception as exc:
            err_msg = f"{type(exc).__name__}: {exc}"
            logger.warning("MCP tool discovery failed for '%s' (%s): %s", server.name, server.resolved_url(), err_msg)
            self._cache[server.name] = _ServerCacheEntry(
                tools=[],
                fetched_at=now_mono,
                status="offline",
                last_error=err_msg[:300],
                last_checked_at=checked_iso,
            )
            return []

    def get_tools_for_user(
        self,
        username: str | None,
        user_circles: list[str] | None = None,
    ) -> tuple[list[dict[str, Any]], dict[str, DiscoveredMCPTool], str]:
        """Return (openai_tools, tool_map, prompt_context_block) scoped strictly to current_user."""
        visible = self.get_visible_servers(username, user_circles)
        if not visible:
            return [], {}, ""

        openai_tools: list[dict[str, Any]] = []
        tool_map: dict[str, DiscoveredMCPTool] = {}
        connected_summaries: list[str] = []

        for server in visible:
            tools = self.discover_tools(server)
            if not tools:
                continue
            caps = ", ".join(server.capabilities) if server.capabilities else "external tools"
            email_hint = f" ({server.user_email})" if server.user_email else ""
            connected_summaries.append(f"- {server.label}{email_hint}: {caps} ({len(tools)} tools, prefix `{server.name}__`)")
            for t in tools:
                tool_map[t.namespaced_name] = t
                openai_tools.append(
                    {
                        "type": "function",
                        "function": {
                            "name": t.namespaced_name,
                            "description": t.description,
                            "parameters": t.input_schema,
                        },
                    }
                )

        if not openai_tools:
            return [], {}, ""

        prompt_block = (
            "\nConnected Live MCP Integrations (available for the active user):\n"
            + "\n".join(connected_summaries)
            + "\nMCP Usage Rules:\n"
            + "- Use connected Calendar/Gmail tools for live schedules, recent emails, or ad-hoc lookups alongside Family Brain memory.\n"
            + "- Mutating external tools (creating/editing calendar events, drafting/sending emails, etc.) NEVER execute silently: "
            + "when you call one, Family Brain queues an inline Approve/Cancel confirmation card for the user and returns `requires_confirmation: true`. "
            + "Summarize the proposed action clearly and tell the user they can click Approve or Cancel below.\n"
            + "- If an MCP tool returns `needs_auth: true` with an `auth_url`, share that link clearly so the user can authorize their account.\n"
        )
        return openai_tools, tool_map, prompt_block

    def call_tool(
        self,
        *,
        server_name: str,
        tool_name: str,
        arguments: dict[str, Any],
        current_user: str | None,
        user_circles: list[str] | None = None,
        timeout_override: float | None = None,
    ) -> dict[str, Any]:
        """Execute a live MCP tool call after strictly re-verifying user scope and tool policy."""
        server = self.get_server(server_name)
        if not server or not server.is_visible_to(current_user, user_circles):
            raise PermissionError(f"MCP server '{server_name}' is not accessible to user '{current_user}'.")
        if not server.allows_tool(tool_name):
            raise PermissionError(f"MCP tool '{tool_name}' is not allowed on server '{server_name}'.")

        # Inject server default arguments (only when omitted) and locked arguments (always enforced)
        call_args = dict(arguments or {})
        defaults = server.resolved_default_args()
        locked = server.resolved_locked_args()
        if defaults or locked:
            with self._lock:
                cached = self._cache.get(server.name)
            schema_props: set[str] = set()
            if cached:
                for dt in cached.tools:
                    if dt.raw_name == tool_name:
                        schema_props = set((dt.input_schema.get("properties") or {}).keys())
                        break
            for dk, dv in defaults.items():
                if dk not in call_args and dv not in (None, ""):
                    if not schema_props or dk in schema_props:
                        call_args[dk] = dv
            for lk, lv in locked.items():
                if lv not in (None, "") and (not schema_props or lk in schema_props):
                    call_args[lk] = lv

        settings = get_settings()
        timeout = float(timeout_override or server.timeout_seconds or settings.mcp_request_timeout_seconds)

        async def _invoke() -> dict[str, Any]:
            async with _open_mcp_session(server, timeout=timeout) as session:
                res = await session.call_tool(name=tool_name, arguments=call_args)
                return _format_mcp_call_result(res)

        try:
            result = self._loop.run(_invoke(), timeout=timeout + 5.0)
            status = "needs_auth" if result.get("needs_auth") else ("error" if result.get("is_error") or not result.get("ok", True) else "ok")
            record_mcp_call(server=server_name, tool=tool_name, status=status)
            return result
        except Exception as exc:
            err_msg = f"{type(exc).__name__}: {exc}"
            record_mcp_call(server=server_name, tool=tool_name, status="error")
            logger.warning("MCP tool call %s__%s failed: %s", server_name, tool_name, err_msg)
            return {"ok": False, "is_error": True, "error": err_msg[:400]}

    def list_servers_status(
        self,
        username: str | None,
        user_circles: list[str] | None = None,
        *,
        is_admin: bool = False,
        probe: bool = False,
        force_refresh: bool = False,
    ) -> list[dict[str, Any]]:
        """Return sanitized connection health & tool summary for Settings -> Connections UI."""
        out: list[dict[str, Any]] = []
        for server in self._get_servers():
            visible = server.is_visible_to(username, user_circles)
            if not visible and not is_admin:
                continue
            if probe and server.enabled:
                self.discover_tools(server, force_refresh=force_refresh)
            cached = self._cache.get(server.name)
            tools_info = [
                {
                    "name": t.raw_name,
                    "namespaced_name": t.namespaced_name,
                    "requires_confirmation": t.requires_confirmation,
                    "description": t.description[:180],
                }
                for t in (cached.tools if cached else [])
            ]
            out.append(
                {
                    "name": server.name,
                    "display_name": server.label,
                    "transport": server.transport,
                    "scope": server.scope,
                    "owner_user": server.owner_user,
                    "allowed_circles": server.allowed_circles,
                    "capabilities": server.capabilities,
                    "user_email": server.user_email,
                    "enabled": server.enabled,
                    "accessible_to_me": visible,
                    "status": "disabled" if not server.enabled else (cached.status if cached else "uninitialized"),
                    "tool_count": len(tools_info),
                    "read_tool_count": sum(1 for t in tools_info if not t["requires_confirmation"]),
                    "confirm_tool_count": sum(1 for t in tools_info if t["requires_confirmation"]),
                    "tools": tools_info,
                    "last_checked_at": cached.last_checked_at if cached else None,
                    "last_error": cached.last_error if cached else None,
                }
            )
        return out

    def invalidate_cache(self, server_name: str | None = None) -> None:
        with self._lock:
            if server_name:
                self._cache.pop(server_name, None)
            else:
                self._cache.clear()
            self._briefing_cache.clear()

    def get_today_calendar_events(
        self,
        username: str | None,
        user_circles: list[str] | None = None,
        reference_date: date | None = None,
    ) -> list[dict[str, Any]]:
        """Fast, cached, non-fatal live Calendar hook for the Home Daily Briefing."""
        cal_servers = [
            s
            for s in self.get_visible_servers(username, user_circles)
            if any(c.lower() == "calendar" for c in (s.capabilities or []))
        ]
        if not cal_servers:
            return []

        today = reference_date or date.today()
        circles_sig = ",".join(sorted({c.strip().lower() for c in (user_circles or []) if str(c).strip()}))
        cache_key = f"{(username or '').lower()}:{circles_sig}:{today.isoformat()}"
        now_mono = time.monotonic()
        with self._lock:
            cached_entry = self._briefing_cache.get(cache_key)
        if cached_entry and (now_mono - cached_entry[0]) < 120.0:
            return cached_entry[1]

        settings = get_settings()
        timeout = float(settings.mcp_briefing_timeout_seconds)
        time_min = datetime(today.year, today.month, today.day, 0, 0, 0, tzinfo=timezone.utc).isoformat()
        time_max = (
            datetime(today.year, today.month, today.day, 23, 59, 59, tzinfo=timezone.utc) + timedelta(days=2)
        ).isoformat()

        collected: list[dict[str, Any]] = []
        for server in cal_servers:
            tools = self.discover_tools(server, timeout_override=timeout)
            if not tools:
                continue
            cal_tool = None
            for candidate in CALENDAR_LIST_TOOL_NAMES:
                for t in tools:
                    if t.raw_name.lower() == candidate and not t.requires_confirmation:
                        cal_tool = t
                        break
                if cal_tool:
                    break
            if not cal_tool:
                continue

            props = set((cal_tool.input_schema.get("properties") or {}).keys())
            args: dict[str, Any] = {}
            if "time_min" in props:
                args["time_min"] = time_min
            elif "timeMin" in props:
                args["timeMin"] = time_min
            if "time_max" in props:
                args["time_max"] = time_max
            elif "timeMax" in props:
                args["timeMax"] = time_max
            if "max_results" in props:
                args["max_results"] = 8
            elif "maxResults" in props:
                args["maxResults"] = 8
            if "calendar_id" in props:
                args["calendar_id"] = "primary"
            elif "calendarId" in props:
                args["calendarId"] = "primary"

            res = self.call_tool(
                server_name=server.name,
                tool_name=cal_tool.raw_name,
                arguments=args,
                current_user=username,
                user_circles=user_circles,
                timeout_override=timeout,
            )
            if res.get("ok"):
                collected.extend(_parse_calendar_events_from_result(res, server.label))

        collected.sort(key=lambda e: str(e.get("start") or "9999"))
        final = collected[:8]
        with self._lock:
            self._briefing_cache[cache_key] = (now_mono, final)
        return final


_manager_singleton: MCPClientManager | None = None


def get_mcp_manager() -> MCPClientManager:
    global _manager_singleton
    if _manager_singleton is None:
        _manager_singleton = MCPClientManager()
    return _manager_singleton
