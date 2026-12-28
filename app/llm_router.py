"""Capability-driven LLM Provider Registry, Task Router & Encrypted Runtime Config (Phase 6D).

Centralizes provider capabilities (vision, JSON mode, tool calling, native web search)
and optional per-task model overrides (`chat`, `extraction`, `vision_ocr`, `web_search`)
so feature services never branch on provider URLs or touch raw SDK clients directly.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from dataclasses import asdict, dataclass
from typing import Any, Literal
from urllib.parse import quote

import httpx
from openai import OpenAI

from app.config import get_settings
from app.observability import extract_usage_tokens, record_llm_call
from app.services.app_settings import (
    clear_settings_cache,
    get_app_setting,
    set_app_setting,
)
from app.services.pii_shield import (
    PII_PLACEHOLDER_SYSTEM_NOTE,
    PIITokenMap,
    redact_openai_messages,
    redact_text_for_policy,
    rehydrate_json_text,
)

logger = logging.getLogger(__name__)

KEY_AI_PROVIDER_CONFIG = "ai_provider_config"

ApiFormat = Literal["openai_compat", "anthropic"]
WebSearchMode = Literal["gemini_grounding", "none"]
TaskSlot = Literal["chat", "extraction", "vision_ocr", "web_search"]


@dataclass(frozen=True)
class ModelCapabilities:
    api_format: ApiFormat = "openai_compat"
    supports_vision: bool = True
    supports_json_mode: bool = True
    supports_tools: bool = True
    web_search_mode: WebSearchMode = "none"
    max_images_per_call: int = 6


@dataclass(frozen=True)
class ProviderPreset:
    id: str
    display_name: str
    default_base_url: str
    default_model: str
    suggested_models: tuple[str, ...]
    capabilities: ModelCapabilities
    requires_api_key: bool = True
    notes: str = ""


PROVIDER_PRESETS: dict[str, ProviderPreset] = {
    "gemini": ProviderPreset(
        id="gemini",
        display_name="Google Gemini (AI Studio)",
        default_base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
        default_model="gemini-2.5-flash",
        suggested_models=("gemini-3.5-flash", "gemini-2.5-flash", "gemini-2.5-pro"),
        capabilities=ModelCapabilities(
            api_format="openai_compat",
            supports_vision=True,
            supports_json_mode=True,
            supports_tools=True,
            web_search_mode="gemini_grounding",
            max_images_per_call=6,
        ),
        notes="Fast multimodal Vision OCR + native Google Search Grounding for live web recipes.",
    ),
    "anthropic": ProviderPreset(
        id="anthropic",
        display_name="Anthropic Claude",
        default_base_url="https://api.anthropic.com/v1",
        default_model="claude-sonnet-4-20250514",
        suggested_models=("claude-sonnet-4-20250514", "claude-3-5-haiku-latest"),
        capabilities=ModelCapabilities(
            api_format="anthropic",
            supports_vision=True,
            supports_json_mode=False,
            supports_tools=True,
            web_search_mode="none",
            max_images_per_call=6,
        ),
        notes="Native Claude Messages API support for structured extraction & multimodal vision.",
    ),
    "openai": ProviderPreset(
        id="openai",
        display_name="OpenAI",
        default_base_url="https://api.openai.com/v1",
        default_model="gpt-4o-mini",
        suggested_models=("gpt-4o-mini", "gpt-4o", "gpt-4.1-mini"),
        capabilities=ModelCapabilities(
            api_format="openai_compat",
            supports_vision=True,
            supports_json_mode=True,
            supports_tools=True,
            web_search_mode="none",
            max_images_per_call=6,
        ),
        notes="Full OpenAI vision, JSON mode, and function calling.",
    ),
    "deepseek": ProviderPreset(
        id="deepseek",
        display_name="DeepSeek",
        default_base_url="https://api.deepseek.com/v1",
        default_model="deepseek-chat",
        suggested_models=("deepseek-chat", "deepseek-reasoner"),
        capabilities=ModelCapabilities(
            api_format="openai_compat",
            supports_vision=False,
            supports_json_mode=True,
            supports_tools=True,
            web_search_mode="none",
            max_images_per_call=0,
        ),
        notes="Cost-effective text reasoning (configure a vision-capable model for photo OCR if needed).",
    ),
    "openrouter": ProviderPreset(
        id="openrouter",
        display_name="OpenRouter (Multi-Model)",
        default_base_url="https://openrouter.ai/api/v1",
        default_model="google/gemini-2.5-flash",
        suggested_models=(
            "google/gemini-2.5-flash",
            "anthropic/claude-sonnet-4",
            "openai/gpt-4o-mini",
            "deepseek/deepseek-chat",
        ),
        capabilities=ModelCapabilities(
            api_format="openai_compat",
            supports_vision=True,
            supports_json_mode=True,
            supports_tools=True,
            web_search_mode="none",
            max_images_per_call=4,
        ),
        notes="Access Claude, Gemini, OpenAI, and DeepSeek through one OpenAI-compatible API key.",
    ),
    "ollama": ProviderPreset(
        id="ollama",
        display_name="Local Ollama (Private / Offline)",
        default_base_url="http://localhost:11434/v1",
        default_model="llama3.2",
        suggested_models=("llama3.2", "qwen2.5:14b", "llava"),
        capabilities=ModelCapabilities(
            api_format="openai_compat",
            supports_vision=False,
            supports_json_mode=True,
            supports_tools=True,
            web_search_mode="none",
            max_images_per_call=0,
        ),
        requires_api_key=False,
        notes="100% local inference; pick a vision model (e.g. llava/llama3.2-vision) for photo OCR.",
    ),
    "custom": ProviderPreset(
        id="custom",
        display_name="Custom OpenAI-Compatible",
        default_base_url="https://api.openai.com/v1",
        default_model="gpt-4o-mini",
        suggested_models=(),
        capabilities=ModelCapabilities(
            api_format="openai_compat",
            supports_vision=True,
            supports_json_mode=True,
            supports_tools=True,
            web_search_mode="none",
            max_images_per_call=4,
        ),
        notes="Any self-hosted vLLM, LiteLLM, Groq, or OpenAI-compatible endpoint.",
    ),
}


@dataclass(frozen=True)
class EffectiveAIConfig:
    provider: str
    base_url: str
    api_key: str
    model: str
    chat_model: str
    extraction_model: str
    vision_model: str
    capabilities: ModelCapabilities
    source: Literal["database", "env"]


def detect_provider_from_url(base_url: str) -> str:
    low = (base_url or "").strip().lower()
    if "generativelanguage.googleapis.com" in low:
        return "gemini"
    if "api.anthropic.com" in low:
        return "anthropic"
    if "api.deepseek.com" in low:
        return "deepseek"
    if "openrouter.ai" in low:
        return "openrouter"
    if "11434" in low or "ollama" in low:
        return "ollama"
    if "api.openai.com" in low or not low:
        return "openai"
    return "custom"


def mask_api_key(key: str) -> str | None:
    clean = (key or "").strip()
    if not clean:
        return None
    if len(clean) <= 8:
        return "••••"
    return f"{clean[:4]}…{clean[-4:]}"


def _parse_json_object(raw_text: str) -> dict[str, Any]:
    """Parse JSON from an LLM response, gracefully stripping markdown ```json fences."""
    text = (raw_text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text).strip()
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        # Fallback: extract outermost {...} object
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end > start:
            parsed = json.loads(text[start : end + 1])
            if isinstance(parsed, dict):
                return parsed
        raise
    return {}


def _load_db_ai_config() -> dict[str, Any] | None:
    from app.db import is_pool_initialized

    if not is_pool_initialized():
        return None
    try:
        raw = get_app_setting(KEY_AI_PROVIDER_CONFIG)
        if not raw:
            return None
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else None
    except Exception as exc:
        logger.debug("DB ai_provider_config unavailable (using env): %s", exc)
        return None


def get_effective_ai_config() -> EffectiveAIConfig:
    """Resolve active AI provider config (encrypted DB override -> env/OpenBao fallback)."""
    settings = get_settings()
    db_cfg = _load_db_ai_config()

    if db_cfg and db_cfg.get("provider"):
        provider = str(db_cfg["provider"]).strip().lower()
        if provider not in PROVIDER_PRESETS:
            provider = "custom"
        preset = PROVIDER_PRESETS[provider]
        base_url = str(db_cfg.get("base_url") or preset.default_base_url).strip()
        api_key = str(db_cfg.get("api_key") or "").strip()
        if not api_key and preset.requires_api_key:
            # Allow keeping env key if user only overrode provider/models
            api_key = (settings.llm_api_key or "").strip()
        model = str(db_cfg.get("model") or preset.default_model).strip()
        chat_model = str(db_cfg.get("chat_model") or "").strip() or model
        extraction_model = str(db_cfg.get("extraction_model") or "").strip() or model
        vision_model = str(db_cfg.get("vision_model") or "").strip() or model
        return EffectiveAIConfig(
            provider=provider,
            base_url=base_url,
            api_key=api_key,
            model=model,
            chat_model=chat_model,
            extraction_model=extraction_model,
            vision_model=vision_model,
            capabilities=preset.capabilities,
            source="database",
        )

    base_url = (settings.llm_base_url or "https://api.openai.com/v1").strip()
    provider = detect_provider_from_url(base_url)
    preset = PROVIDER_PRESETS.get(provider, PROVIDER_PRESETS["custom"])
    model = (settings.llm_model or preset.default_model).strip()
    return EffectiveAIConfig(
        provider=provider,
        base_url=base_url,
        api_key=(settings.llm_api_key or "").strip(),
        model=model,
        chat_model=model,
        extraction_model=model,
        vision_model=model,
        capabilities=preset.capabilities,
        source="env",
    )


def save_ai_config(payload: dict[str, Any]) -> dict[str, Any]:
    """Validate and save encrypted AI provider config into `app_settings`."""
    provider = str(payload.get("provider") or "").strip().lower()
    if provider not in PROVIDER_PRESETS:
        raise ValueError(f"Unsupported provider '{provider}'. Choose one of: {', '.join(PROVIDER_PRESETS)}")
    preset = PROVIDER_PRESETS[provider]

    existing_db = _load_db_ai_config() or {}
    base_url = str(payload.get("base_url") or preset.default_base_url).strip()
    if not base_url.startswith(("http://", "https://")):
        raise ValueError("base_url must start with http:// or https://")

    model = str(payload.get("model") or preset.default_model).strip()
    if not model:
        raise ValueError("Primary model name is required.")

    raw_key = payload.get("api_key")
    if raw_key is not None and str(raw_key).strip():
        api_key = str(raw_key).strip()
    else:
        api_key = str(existing_db.get("api_key") or "").strip()

    stored = {
        "provider": provider,
        "base_url": base_url,
        "api_key": api_key,
        "model": model,
        "chat_model": str(payload.get("chat_model") or "").strip(),
        "extraction_model": str(payload.get("extraction_model") or "").strip(),
        "vision_model": str(payload.get("vision_model") or "").strip(),
    }
    set_app_setting(KEY_AI_PROVIDER_CONFIG, json.dumps(stored), encrypted=True)
    return get_public_ai_config()


def reset_ai_config() -> dict[str, Any]:
    """Delete DB override so Krakari reverts to env/OpenBao defaults."""
    from app.db import get_conn

    with get_conn() as conn:
        conn.execute("DELETE FROM app_settings WHERE key = %s", (KEY_AI_PROVIDER_CONFIG,))
        conn.commit()
    clear_settings_cache()
    return get_public_ai_config()


def get_public_ai_config() -> dict[str, Any]:
    """Return safe, redacted AI configuration + preset catalog for the Settings UI."""
    cfg = get_effective_ai_config()
    return {
        "provider": cfg.provider,
        "base_url": cfg.base_url,
        "model": cfg.model,
        "chat_model": cfg.chat_model,
        "extraction_model": cfg.extraction_model,
        "vision_model": cfg.vision_model,
        "has_api_key": bool(cfg.api_key),
        "api_key_hint": mask_api_key(cfg.api_key),
        "source": cfg.source,
        "capabilities": asdict(cfg.capabilities),
        "presets": [
            {
                "id": p.id,
                "display_name": p.display_name,
                "default_base_url": p.default_base_url,
                "default_model": p.default_model,
                "suggested_models": list(p.suggested_models),
                "requires_api_key": p.requires_api_key,
                "notes": p.notes,
                "capabilities": asdict(p.capabilities),
            }
            for p in PROVIDER_PRESETS.values()
        ],
    }


_CLIENT_POOL_LOCK = threading.Lock()
_OPENAI_CLIENT_POOL: dict[tuple[str, str, float, int], OpenAI] = {}


def get_openai_client(
    base_url: str,
    api_key: str,
    *,
    timeout: float = 90.0,
    max_retries: int = 2,
) -> OpenAI:
    """Return a thread-safe pooled OpenAI-compatible SDK client (reuses HTTP keep-alive connections)."""
    key = (base_url.strip(), api_key or "ollama", float(timeout), int(max_retries))
    with _CLIENT_POOL_LOCK:
        client = _OPENAI_CLIENT_POOL.get(key)
        if client is None:
            if len(_OPENAI_CLIENT_POOL) >= 8:
                _OPENAI_CLIENT_POOL.clear()
            client = OpenAI(
                base_url=key[0],
                api_key=key[1],
                timeout=key[2],
                max_retries=key[3],
            )
            _OPENAI_CLIENT_POOL[key] = client
        return client


def clear_openai_client_cache() -> None:
    with _CLIENT_POOL_LOCK:
        _OPENAI_CLIENT_POOL.clear()


def execute_openai_completion(
    client: OpenAI,
    *,
    operation: str,
    token_map: PIITokenMap | None = None,
    redactor: Any = None,
    **kwargs: Any,
) -> Any:
    """Unified OpenAI-compatible completion transport with Stage 1 PII Shield, JSON-safe rehydration & metrics."""
    start = time.perf_counter()
    call_kwargs = dict(kwargs)
    base_url = str(getattr(client, "base_url", "") or "")
    active_tmap = token_map
    redact_fn = redactor or redact_openai_messages
    if "messages" in call_kwargs:
        safe_messages, active_tmap = redact_fn(
            call_kwargs["messages"],
            base_url=base_url,
            token_map=token_map,
            inject_system_note=True,
        )
        call_kwargs["messages"] = safe_messages
    try:
        completion = client.chat.completions.create(**call_kwargs)
        if active_tmap is not None and active_tmap.has_tokens:
            resp_fmt = call_kwargs.get("response_format")
            is_json_fmt = isinstance(resp_fmt, dict) and str(resp_fmt.get("type") or "").startswith("json")
            for choice in getattr(completion, "choices", None) or []:
                msg = getattr(choice, "message", None)
                if msg is not None and isinstance(getattr(msg, "content", None), str):
                    msg.content = (
                        rehydrate_json_text(msg.content, active_tmap)
                        if is_json_fmt
                        else active_tmap.rehydrate(msg.content)
                    )
        elapsed = time.perf_counter() - start
        in_tok, out_tok, reason_tok = extract_usage_tokens(getattr(completion, "usage", None))
        model_used = getattr(completion, "model", None) or kwargs.get("model") or "unknown"
        record_llm_call(
            model=str(model_used),
            operation=operation,
            status="ok",
            input_tokens=in_tok,
            output_tokens=out_tok,
            reasoning_tokens=reason_tok,
            duration_seconds=elapsed,
        )
        return completion
    except Exception:
        elapsed = time.perf_counter() - start
        record_llm_call(
            model=str(kwargs.get("model") or "unknown"),
            operation=operation,
            status="error",
            duration_seconds=elapsed,
        )
        raise


class LLMRouter:
    """High-level capability-aware router for structured JSON, vision & web-grounded calls."""

    def resolve_model(self, task: TaskSlot, cfg: EffectiveAIConfig | None = None) -> str:
        active = cfg or get_effective_ai_config()
        if task == "chat":
            return active.chat_model
        if task == "extraction":
            return active.extraction_model
        if task == "vision_ocr":
            return active.vision_model
        return active.model

    def _call_anthropic_messages(
        self,
        *,
        cfg: EffectiveAIConfig,
        model: str,
        system_prompt: str,
        user_prompt: str,
        images: list[tuple[str, str]] | None = None,
        temperature: float = 0.2,
        max_tokens: int = 4096,
    ) -> str:
        """Call Anthropic's native Messages API over HTTPS (zero extra SDK dependencies)."""
        content: list[dict[str, Any]] = []
        for mime, b64 in (images or [])[: cfg.capabilities.max_images_per_call]:
            content.append(
                {
                    "type": "image",
                    "source": {"type": "base64", "media_type": mime, "data": b64},
                }
            )
        content.append({"type": "text", "text": user_prompt})
        url = f"{cfg.base_url.rstrip('/')}/messages"
        resp = httpx.post(
            url,
            headers={
                "x-api-key": cfg.api_key,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            },
            json={
                "model": model,
                "max_tokens": max_tokens,
                "temperature": temperature,
                "system": system_prompt,
                "messages": [{"role": "user", "content": content}],
            },
            timeout=60.0,
            follow_redirects=False,
        )
        if resp.status_code >= 400:
            raise RuntimeError(f"Anthropic API error ({resp.status_code}): {resp.text[:240]}")
        data = resp.json()
        parts = [
            str(b.get("text") or "")
            for b in (data.get("content") or [])
            if isinstance(b, dict) and b.get("type") == "text"
        ]
        return "\n".join(parts).strip()

    def extract_json(
        self,
        *,
        task: TaskSlot = "extraction",
        system_prompt: str,
        user_prompt: str,
        images: list[tuple[str, str]] | None = None,
        temperature: float = 0.1,
    ) -> dict[str, Any]:
        """Execute a structured JSON extraction call routed by provider capabilities.

        Args:
            images: Optional list of `(mime_type, base64_data)` tuples for multimodal extraction.
        """
        cfg = get_effective_ai_config()
        preset = PROVIDER_PRESETS.get(cfg.provider, PROVIDER_PRESETS["custom"])
        if preset.requires_api_key and not cfg.api_key:
            raise RuntimeError("LLM API key is not configured. Add one in Settings -> AI Provider.")

        effective_task: TaskSlot = "vision_ocr" if images else task
        model = self.resolve_model(effective_task, cfg)

        if images and not cfg.capabilities.supports_vision:
            raise RuntimeError(
                f"Active provider '{cfg.provider}' ({model}) does not support multimodal image input. "
                "Switch to a vision-capable provider (Gemini, Claude, OpenAI, OpenRouter) in Settings -> AI Provider."
            )

        if cfg.capabilities.api_format == "anthropic":
            start = time.perf_counter()
            tmap = PIITokenMap()
            safe_sys, _ = redact_text_for_policy(system_prompt, base_url=cfg.base_url, token_map=tmap)
            safe_user, _ = redact_text_for_policy(user_prompt, base_url=cfg.base_url, token_map=tmap)
            if tmap.has_tokens:
                safe_sys = f"{safe_sys}\n\n{PII_PLACEHOLDER_SYSTEM_NOTE}"
            try:
                raw = self._call_anthropic_messages(
                    cfg=cfg,
                    model=model,
                    system_prompt=safe_sys,
                    user_prompt=safe_user,
                    images=images,
                    temperature=temperature,
                )
                record_llm_call(
                    model=model,
                    operation=f"router_{effective_task}",
                    status="ok",
                    duration_seconds=time.perf_counter() - start,
                )
            except Exception:
                record_llm_call(
                    model=model,
                    operation=f"router_{effective_task}",
                    status="error",
                    duration_seconds=time.perf_counter() - start,
                )
                raise
            if tmap.has_tokens:
                raw = rehydrate_json_text(raw, tmap)
            return _parse_json_object(raw)

        client = get_openai_client(cfg.base_url, cfg.api_key or "ollama", timeout=60.0)
        if images:
            img_parts = [
                {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}}
                for mime, b64 in images[: max(1, cfg.capabilities.max_images_per_call)]
            ]
            user_content: Any = [{"type": "text", "text": user_prompt}, *img_parts]
        else:
            user_content = user_prompt

        tmap = PIITokenMap()
        kwargs: dict[str, Any] = {
            "model": model,
            "temperature": temperature,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content},
            ],
        }
        if cfg.capabilities.supports_json_mode:
            kwargs["response_format"] = {"type": "json_object"}

        resp = execute_openai_completion(
            client,
            operation=f"router_{effective_task}",
            token_map=tmap,
            **kwargs,
        )
        raw = (resp.choices[0].message.content or "{}").strip()
        if tmap.has_tokens and not cfg.capabilities.supports_json_mode:
            raw = rehydrate_json_text(raw, tmap)
        return _parse_json_object(raw)

    def web_search(self, prompt: str, *, max_sources: int = 10) -> dict[str, Any]:
        """Run provider-native web search grounding when supported by the active model."""
        cfg = get_effective_ai_config()
        if cfg.capabilities.web_search_mode != "gemini_grounding":
            return {"used": False, "provider": cfg.provider, "candidates": [], "summary": ""}
        if not cfg.api_key:
            return {"used": False, "provider": cfg.provider, "candidates": [], "summary": ""}

        clean_model = self.resolve_model("web_search", cfg).removeprefix("models/")
        endpoint = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{quote(clean_model, safe='.-_')}:generateContent"
        )
        safe_prompt, tmap = redact_text_for_policy(prompt, base_url=endpoint)
        try:
            resp = httpx.post(
                endpoint,
                headers={"Content-Type": "application/json", "x-goog-api-key": cfg.api_key},
                json={
                    "contents": [{"parts": [{"text": safe_prompt}]}],
                    "tools": [{"google_search": {}}],
                    "generationConfig": {"temperature": 0.3},
                },
                timeout=25.0,
                follow_redirects=False,
            )
            if resp.status_code >= 400:
                logger.warning("Gemini search grounding returned HTTP %s", resp.status_code)
                return {"used": False, "provider": cfg.provider, "candidates": [], "summary": ""}
            data = resp.json()
        except Exception as exc:
            logger.warning("Gemini search grounding failed: %s", exc)
            return {"used": False, "provider": cfg.provider, "candidates": [], "summary": ""}

        cand0 = (data.get("candidates") or [{}])[0]
        text_parts = [
            str(p.get("text") or "")
            for p in ((cand0.get("content") or {}).get("parts") or [])
            if isinstance(p, dict) and p.get("text")
        ]
        grounded_summary = "\n".join(text_parts).strip()
        if tmap.has_tokens and grounded_summary:
            grounded_summary = tmap.rehydrate(grounded_summary)

        chunks = (cand0.get("groundingMetadata") or {}).get("groundingChunks") or []
        web_candidates: list[dict[str, str]] = []
        seen: set[str] = set()
        for ch in chunks:
            web = (ch.get("web") or {}) if isinstance(ch, dict) else {}
            uri = str(web.get("uri") or "").strip()
            title = str(web.get("title") or "").strip()
            if uri.startswith(("http://", "https://")) and uri not in seen:
                seen.add(uri)
                web_candidates.append({"title": title or uri, "url": uri})

        return {
            "used": True,
            "provider": cfg.provider,
            "candidates": web_candidates[:max_sources],
            "summary": grounded_summary[:3500],
        }

    def test_connection(self, candidate: dict[str, Any] | None = None) -> dict[str, Any]:
        """Probe active or candidate AI provider credentials with a tiny ping prompt."""
        base_cfg = get_effective_ai_config()
        if candidate:
            prov = str(candidate.get("provider") or base_cfg.provider).strip().lower()
            preset = PROVIDER_PRESETS.get(prov, PROVIDER_PRESETS["custom"])
            key = str(candidate.get("api_key") or "").strip() or base_cfg.api_key
            cfg = EffectiveAIConfig(
                provider=prov,
                base_url=str(candidate.get("base_url") or preset.default_base_url).strip(),
                api_key=key,
                model=str(candidate.get("model") or preset.default_model).strip(),
                chat_model=str(candidate.get("chat_model") or candidate.get("model") or preset.default_model).strip(),
                extraction_model=str(candidate.get("extraction_model") or candidate.get("model") or preset.default_model).strip(),
                vision_model=str(candidate.get("vision_model") or candidate.get("model") or preset.default_model).strip(),
                capabilities=preset.capabilities,
                source="database",
            )
        else:
            cfg = base_cfg

        start = time.perf_counter()
        try:
            if cfg.capabilities.api_format == "anthropic":
                reply = self._call_anthropic_messages(
                    cfg=cfg,
                    model=cfg.model,
                    system_prompt="Reply with OK.",
                    user_prompt="Ping",
                    temperature=0.0,
                    max_tokens=16,
                )
            else:
                client = get_openai_client(cfg.base_url, cfg.api_key or "ollama", timeout=15.0)
                resp = client.chat.completions.create(
                    model=cfg.model,
                    max_tokens=16,
                    messages=[{"role": "user", "content": "Reply with OK."}],
                )
                reply = (resp.choices[0].message.content or "").strip()
            elapsed_ms = int((time.perf_counter() - start) * 1000)
            return {
                "ok": True,
                "provider": cfg.provider,
                "model": cfg.model,
                "latency_ms": elapsed_ms,
                "reply": reply[:40],
                "capabilities": asdict(cfg.capabilities),
            }
        except Exception as exc:
            return {
                "ok": False,
                "provider": cfg.provider,
                "model": cfg.model,
                "error": str(exc)[:300],
            }


_ROUTER = LLMRouter()


def get_llm_router() -> LLMRouter:
    return _ROUTER
