"""Unit tests for Phase 6D pluggable provider seams & Household Profile settings."""

from __future__ import annotations

from datetime import date
from typing import Any
from unittest.mock import patch

import pytest

from app.config import get_settings
from app.pdf_extractors import (
    available_ocr_providers,
    get_ocr_provider,
    register_ocr_provider,
)
from app.services import connectors, household, notifications


class _FakeConnectorProvider:
    provider = "mock_cal"
    display_name = "Mock Calendar"
    description = "Synthetic test connector"
    capabilities = ["calendar"]
    server_name = "connector_mock_cal"

    def is_configured(self) -> bool:
        return True

    def authorize_url(self, *, redirect_uri: str, state: str, code_challenge: str) -> str:
        return f"https://mock.example/oauth?redirect_uri={redirect_uri}&state={state}&cc={code_challenge}"

    def exchange_code(self, *, code: str, code_verifier: str, redirect_uri: str) -> dict[str, Any]:
        return {"access_token": f"tok-{code}", "refresh_token": "ref-1", "expires_in": 3600, "scopes": ["read"]}

    def refresh_token(self, *, refresh_token: str) -> dict[str, Any] | None:
        return {"access_token": "tok-refreshed", "expires_in": 3600}

    def revoke_token(self, *, tokens: dict[str, Any]) -> None:
        return None

    def test_connection(self, username: str) -> dict[str, Any]:
        return {"ok": True, "provider": self.provider, "user": username}

    def get_tools(self, username: str) -> tuple[list[dict[str, Any]], dict[str, Any], str]:
        return (
            [{"type": "function", "function": {"name": "connector__mock_cal__ping"}}],
            {"connector__mock_cal__ping": {"raw_name": "ping"}},
            "Mock calendar connected.",
        )

    def call_tool(self, *, tool_name: str, arguments: dict[str, Any], current_user: str) -> dict[str, Any]:
        return {"ok": True, "tool": tool_name, "user": current_user, "args": arguments}

    def get_briefing_items(
        self, *, username: str | None, reference_date: date | None = None
    ) -> list[dict[str, Any]]:
        return [{"title": "Mock Standup", "start": "09:00", "source": "Mock Calendar"}]


def test_connector_provider_registry_pluggability(monkeypatch):
    monkeypatch.setenv("NOTIFICATION_ACTION_SECRET", "test-action-secret-for-unit-tests")
    get_settings.cache_clear()
    assert connectors.get_connector_provider("google") is not None
    fake = _FakeConnectorProvider()
    connectors.register_connector_provider(fake)
    try:
        assert connectors.get_connector_provider("mock_cal") is fake
        assert "mock_cal" in connectors.SUPPORTED_PROVIDERS

        auth_url = connectors.build_authorize_url(
            username="Alex", provider="mock_cal", request_base_url="https://app.krakari.test"
        )
        assert auth_url.startswith("https://mock.example/oauth?")
        assert "/api/connectors/mock_cal/callback" in auth_url

        assert connectors.test_connector("Alex", "mock_cal") == {"ok": True, "provider": "mock_cal", "user": "Alex"}

        res = connectors.call_registered_connector_tool(
            server_name="connector_mock_cal",
            tool_name="ping",
            arguments={"hello": "world"},
            current_user="Alex",
        )
        assert res == {"ok": True, "tool": "ping", "user": "Alex", "args": {"hello": "world"}}

        # Unknown server fails cleanly
        unknown = connectors.call_registered_connector_tool(
            server_name="connector_nonexistent",
            tool_name="ping",
            arguments={},
            current_user="Alex",
        )
        assert unknown["ok"] is False and unknown["is_error"] is True

        # Briefing aggregation picks up registered plugin without modifying insights.py
        with patch("app.services.google_connector.get_google_calendar_today", return_value=[]):
            events = connectors.get_all_connector_briefing_events(username="Alex", reference_date=date(2026, 12, 23))
        assert any(e["title"] == "Mock Standup" for e in events)
    finally:
        connectors.unregister_connector_provider("mock_cal")
        get_settings.cache_clear()
    assert connectors.get_connector_provider("mock_cal") is None


class _FakeLocalOCRProvider:
    name = "fake_rapidocr"

    def is_available(self) -> bool:
        return True

    def extract_text(self, image_bytes: bytes, mime_type: str, *, filename: str = "image.jpg") -> str:
        return f"LOCAL_OCR({filename},{len(image_bytes)})"


def test_ocr_provider_registry_and_unified_page_limit(monkeypatch):
    assert "cloud_vision" in available_ocr_providers()
    assert get_ocr_provider("cloud_vision").name == "cloud_vision"
    assert get_settings().max_pdf_ocr_pages == 25

    register_ocr_provider("fake_rapidocr", _FakeLocalOCRProvider)
    monkeypatch.setenv("OCR_BACKEND", "fake_rapidocr")
    get_settings.cache_clear()
    try:
        provider = get_ocr_provider()
        assert provider.name == "fake_rapidocr"
        assert provider.is_available() is True
        assert provider.extract_text(b"abc", "image/png", filename="scan.png") == "LOCAL_OCR(scan.png,3)"

        with pytest.raises(ValueError, match="Unknown OCR_BACKEND"):
            get_ocr_provider("does_not_exist")
    finally:
        get_settings.cache_clear()


class _FakeSlackChannel:
    name = "slack_test"

    def __init__(self) -> None:
        self.received: list[tuple[str, str]] = []

    def is_enabled(self, prefs: dict[str, Any]) -> bool:
        return bool(prefs.get("slack_test_enabled"))

    def deliver(self, username: str, msg: notifications.NotificationMessage, prefs: dict[str, Any]) -> tuple[str, str]:
        self.received.append((username, msg.title))
        return "sent", "sent_via_slack"


def test_notification_channel_registry_and_no_example_email_fallback(monkeypatch):
    assert set(["ntfy", "email", "webpush"]).issubset(set(notifications.available_notification_channels()))

    fake_chan = _FakeSlackChannel()
    notifications.register_notification_channel(fake_chan)
    try:
        with patch("app.services.notifications._log_delivery"):
            results = notifications.dispatch_to_user(
                username="Alex",
                kind="test",
                title="Hello Plugin",
                text_body="Body text",
                prefs={"slack_test_enabled": True},
            )
        assert results["slack_test"] == "sent_via_slack"
        assert fake_chan.received == [("Alex", "Hello Plugin")]
    finally:
        notifications.unregister_notification_channel("slack_test")

    # Verify SMTP requires explicit SMTP_FROM or SMTP_USERNAME (no hardcoded example.com fallback)
    monkeypatch.setenv("SMTP_HOST", "smtp.test.internal")
    monkeypatch.setenv("SMTP_FROM", "")
    monkeypatch.setenv("SMTP_USERNAME", "")
    get_settings.cache_clear()
    try:
        with pytest.raises(RuntimeError, match="SMTP_FROM"):
            notifications.send_email(to_address="u@test.internal", subject="Hi", text_body="Body")
    finally:
        get_settings.cache_clear()


def test_household_profile_defaults_and_ai_instructions_prompt():
    with patch("app.services.household._get_db_settings_cached", return_value=None):
        prof = household.get_household_profile()
        assert prof["default_shopping_lists"] == ["Groceries", "Costco"]
        assert prof["pantry_locations"] == ["fridge", "freezer", "pantry", "backstock"]
        assert household.get_household_ai_instructions_prompt() == ""

    custom = {
        "profile": {
            "household_name": "Oakwood House",
            "ai_instructions": "Use US customary units and keep meal plans nut-free.",
            "default_shopping_lists": ["Groceries", "Trader Joe's"],
            "pantry_locations": ["fridge", "garage freezer"],
        }
    }
    with patch("app.services.household._get_db_settings_cached", return_value=custom):
        prof = household.get_household_profile()
        assert prof["household_name"] == "Oakwood House"
        assert prof["default_shopping_lists"] == ["Groceries", "Trader Joe's"]
        assert prof["pantry_locations"] == ["fridge", "garage freezer"]
        prompt = household.get_household_ai_instructions_prompt()
        assert "nut-free" in prompt
        assert "Trader Joe's" in prompt
        assert "garage freezer" in prompt
