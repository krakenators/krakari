"""Unit tests for Phase 5B Privacy Shield (Stage 1 deterministic PII redaction)."""

from __future__ import annotations

from unittest.mock import patch

import pytest

from app.config import get_settings
from app.services.pii_shield import (
    PrivacyPolicyBlockedError,
    is_local_llm_base_url,
    redact_openai_messages,
    redact_text,
)


def test_redacts_ssn_ein_card_routing_acct_iban_and_rehydrates():
    sample = (
        "Applicant SSN 123-45-6789 (confirmed SSN: 123456789). "
        "Employer EIN: 12-3456789. "
        "Card 4111-1111-1111-1111. "
        "Routing: 021000021, Account #: 00123456789. "
        "IBAN GB82 WEST 1234 5698 7654 32."
    )
    redacted, tmap = redact_text(sample)

    # Zero raw sensitive values remain in the outbound payload
    assert "123-45-6789" not in redacted
    assert "123456789" not in redacted
    assert "12-3456789" not in redacted
    assert "4111-1111-1111-1111" not in redacted
    assert "021000021" not in redacted
    assert "00123456789" not in redacted
    assert "GB82 WEST 1234 5698 7654 32" not in redacted

    # Deterministic placeholder reuse for same normalized SSN
    assert redacted.count("[SSN_1]") == 2
    assert "[EIN_1]" in redacted
    assert "[CARD_1]" in redacted
    assert "[ROUTING_1]" in redacted
    assert "[ACCT_1]" in redacted
    assert "[IBAN_1]" in redacted

    # Re-hydrates locally cleanly
    rehydrated = tmap.rehydrate(
        "Found [SSN_1], card [CARD_1], routing [ROUTING_1], acct [ACCT_1], EIN [EIN_1], IBAN [IBAN_1]."
    )
    assert "123-45-6789" in rehydrated
    assert "4111-1111-1111-1111" in rehydrated
    assert "021000021" in rehydrated
    assert "00123456789" in rehydrated
    assert "12-3456789" in rehydrated
    assert "GB82 WEST 1234 5698 7654 32" in rehydrated


def test_ignores_normal_household_numbers_and_invalid_checksums():
    benign = (
        "Vet visit on 2026-12-24 cost $148.50. "
        "Phone 555-867-5309, zip 20171. "
        "Invalid card 4111-1111-1111-1112. "
        "Order #1234567890123456. "
        "Invalid routing: 123456789."
    )
    redacted, tmap = redact_text(benign)
    assert redacted == benign
    assert not tmap.has_tokens


def test_redact_openai_messages_policies_and_local_only_blocking(monkeypatch):
    messages = [{"role": "user", "content": "My SSN is 123-45-6789."}]

    # tokenized_cloud redacts without mutating original
    monkeypatch.setenv("PII_SHIELD_ENABLED", "true")
    monkeypatch.setenv("PII_PRIVACY_POLICY", "tokenized_cloud")
    get_settings.cache_clear()
    try:
        safe, tmap = redact_openai_messages(
            messages, base_url="https://generativelanguage.googleapis.com/v1beta/openai/"
        )
        assert "123-45-6789" not in safe[0]["content"]
        assert "[SSN_1]" in safe[0]["content"]
        assert "123-45-6789" in messages[0]["content"]  # original untouched
        assert tmap.rehydrate(safe[0]["content"]) == "My SSN is 123-45-6789."

        # local_only blocks cloud endpoints
        monkeypatch.setenv("PII_PRIVACY_POLICY", "local_only")
        get_settings.cache_clear()
        with pytest.raises(PrivacyPolicyBlockedError):
            redact_openai_messages(
                messages, base_url="https://generativelanguage.googleapis.com/v1beta/openai/"
            )

        # local_only allows localhost / cluster Ollama endpoints
        allowed, _ = redact_openai_messages(
            messages, base_url="http://ollama-embed.family-rag.svc.cluster.local:11434/v1"
        )
        assert allowed == messages

        # direct_cloud bypasses tokenization
        monkeypatch.setenv("PII_PRIVACY_POLICY", "direct_cloud")
        get_settings.cache_clear()
        passthrough, ptmap = redact_openai_messages(
            messages, base_url="https://generativelanguage.googleapis.com/v1beta/openai/"
        )
        assert passthrough == messages
        assert not ptmap.has_tokens
    finally:
        get_settings.cache_clear()


def test_is_local_llm_base_url():
    assert is_local_llm_base_url("http://localhost:11434/v1") is True
    assert is_local_llm_base_url("http://127.0.0.1:11434/v1") is True
    assert is_local_llm_base_url("http://ollama:11434/v1") is True
    assert is_local_llm_base_url("http://ollama.family-rag.svc.cluster.local:11434/v1") is True
    assert is_local_llm_base_url("https://generativelanguage.googleapis.com/v1beta/openai/") is False
    assert is_local_llm_base_url("https://api.openai.com/v1") is False


def test_fail_closed_when_redaction_raises(monkeypatch):
    from app.llm import LLMClient

    monkeypatch.setenv("PII_SHIELD_ENABLED", "true")
    monkeypatch.setenv("PII_PRIVACY_POLICY", "tokenized_cloud")
    get_settings.cache_clear()
    try:
        client = LLMClient()
        # Inject fake OpenAI client to prove .create() is NEVER called when redaction fails
        called = False

        class _FakeCompletions:
            def create(self, **kwargs):
                nonlocal called
                called = True
                raise AssertionError("Must not reach upstream LLM when PII shield fails!")

        class _FakeChat:
            completions = _FakeCompletions()

        class _FakeOpenAI:
            base_url = "https://generativelanguage.googleapis.com/v1beta/openai/"
            chat = _FakeChat()

        client._client = _FakeOpenAI()  # type: ignore[assignment]
        with patch("app.llm.redact_openai_messages", side_effect=RuntimeError("vault failure")):
            with pytest.raises(RuntimeError, match="vault failure"):
                client._create_completion("test", messages=[{"role": "user", "content": "secret"}])
        assert called is False
    finally:
        get_settings.cache_clear()
