"""Unit tests for capability-driven LLMRouter, provider presets, Anthropic native API & redaction."""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest

from app.config import get_settings
from app.llm_router import (
    LLMRouter,
    _parse_json_object,
    detect_provider_from_url,
    get_effective_ai_config,
    get_public_ai_config,
    mask_api_key,
)


def test_detect_provider_from_url_and_masking():
    assert detect_provider_from_url("https://generativelanguage.googleapis.com/v1beta/openai/") == "gemini"
    assert detect_provider_from_url("https://api.anthropic.com/v1") == "anthropic"
    assert detect_provider_from_url("https://api.deepseek.com/v1") == "deepseek"
    assert detect_provider_from_url("https://openrouter.ai/api/v1") == "openrouter"
    assert detect_provider_from_url("http://ollama:11434/v1") == "ollama"
    assert detect_provider_from_url("https://api.openai.com/v1") == "openai"
    assert detect_provider_from_url("https://my-litellm.internal/v1") == "custom"

    assert mask_api_key("AIzaSyD1234567890abcd") == "AIza…abcd"
    assert mask_api_key("") is None


def test_parse_json_object_strips_markdown_fences():
    fenced = '```json\n{"store": "Lidl", "deals": []}\n```'
    assert _parse_json_object(fenced) == {"store": "Lidl", "deals": []}


def test_effective_ai_config_capabilities_and_redaction(monkeypatch):
    monkeypatch.setenv("LLM_BASE_URL", "https://generativelanguage.googleapis.com/v1beta/openai/")
    monkeypatch.setenv("LLM_API_KEY", "AIzaSecretKey1234567890")
    monkeypatch.setenv("LLM_MODEL", "gemini-3.5-flash")
    get_settings.cache_clear()
    try:
        with patch("app.llm_router._load_db_ai_config", return_value=None):
            cfg = get_effective_ai_config()
            assert cfg.provider == "gemini"
            assert cfg.capabilities.supports_vision is True
            assert cfg.capabilities.web_search_mode == "gemini_grounding"

            pub = get_public_ai_config()
            assert pub["has_api_key"] is True
            assert pub["api_key_hint"] == "AIza…7890"
            assert "AIzaSecretKey1234567890" not in json.dumps(pub)
    finally:
        get_settings.cache_clear()


def test_router_anthropic_native_extract_json_and_deepseek_vision_guard(monkeypatch):
    router = LLMRouter()

    # 1. Anthropic native Messages API path
    anthropic_db = {
        "provider": "anthropic",
        "base_url": "https://api.anthropic.com/v1",
        "api_key": "sk-ant-test-key",
        "model": "claude-sonnet-4-20250514",
        "extraction_model": "claude-3-5-haiku-latest",
    }
    mock_resp = MagicMock(status_code=200)
    mock_resp.json.return_value = {
        "content": [{"type": "text", "text": '```json\n{"store": "Costco", "deals": [{"item_name": "Butter"}]}\n```'}]
    }
    with (
        patch("app.llm_router._load_db_ai_config", return_value=anthropic_db),
        patch("app.llm_router.httpx.post", return_value=mock_resp) as mock_post,
    ):
        parsed = router.extract_json(
            task="extraction",
            system_prompt="Extract deals.",
            user_prompt="Costco Butter $3 off",
        )
        assert parsed["store"] == "Costco"
        assert mock_post.call_args.kwargs["json"]["model"] == "claude-3-5-haiku-latest"
        assert mock_post.call_args.kwargs["follow_redirects"] is False

    # 2. Text-only provider (DeepSeek) rejects multimodal image input cleanly
    deepseek_db = {
        "provider": "deepseek",
        "base_url": "https://api.deepseek.com/v1",
        "api_key": "sk-ds-test-key",
        "model": "deepseek-chat",
    }
    with patch("app.llm_router._load_db_ai_config", return_value=deepseek_db):
        with pytest.raises(RuntimeError, match="does not support multimodal image input"):
            router.extract_json(
                task="extraction",
                system_prompt="Extract deals.",
                user_prompt="See image",
                images=[("image/jpeg", "AAAA")],
            )
        # Web search gracefully returns used=False on non-Gemini providers
        ws = router.web_search("chicken recipes")
        assert ws["used"] is False


def test_router_gemini_web_search_grounding(monkeypatch):
    monkeypatch.setenv("LLM_BASE_URL", "https://generativelanguage.googleapis.com/v1beta/openai/")
    monkeypatch.setenv("LLM_API_KEY", "AIzaTestKey1234")
    monkeypatch.setenv("LLM_MODEL", "gemini-3.5-flash")
    get_settings.cache_clear()

    mock_resp = MagicMock(status_code=200)
    mock_resp.json.return_value = {
        "candidates": [
            {
                "content": {"parts": [{"text": "Great chicken skillet recipe"}]},
                "groundingMetadata": {
                    "groundingChunks": [
                        {"web": {"title": "Budget Bytes", "uri": "https://www.budgetbytes.com/chicken-skillet/"}}
                    ]
                },
            }
        ]
    }
    try:
        with (
            patch("app.llm_router._load_db_ai_config", return_value=None),
            patch("app.llm_router.httpx.post", return_value=mock_resp) as mock_post,
        ):
            res = LLMRouter().web_search("chicken dinner recipes")
            assert res["used"] is True
            assert res["candidates"][0]["url"] == "https://www.budgetbytes.com/chicken-skillet/"
            assert mock_post.call_args.kwargs["json"]["tools"] == [{"google_search": {}}]
    finally:
        get_settings.cache_clear()
