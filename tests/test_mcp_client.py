"""Unit tests for Phase 2D Generic MCP Client, per-user scoping, and confirmation safety rails."""

from __future__ import annotations

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from app.mcp_client import (
    DiscoveredMCPTool,
    MCPClientManager,
    MCPServerConfig,
    _format_mcp_call_result,
    _parse_calendar_events_from_result,
    parse_mcp_servers_json,
    sanitize_json_schema_for_llm,
)
from app.services.chat import _build_tool_executor
from app.services.mcp_actions import build_action_summary


def test_mcp_server_visibility_scoping():
    household_srv = MCPServerConfig(
        name="gcal_family",
        url="http://gcal-family:8000/mcp",
        scope="household",
    )
    brett_srv = MCPServerConfig(
        name="google_brett",
        url="http://google-alex:8000/mcp",
        scope="personal",
        owner_user="Alex",
    )
    parents_srv = MCPServerConfig(
        name="finance_mcp",
        url="http://finance-mcp:8000/mcp",
        scope="circle",
        allowed_circles=["parents"],
    )
    disabled_srv = MCPServerConfig(
        name="disabled_srv",
        url="http://disabled:8000/mcp",
        scope="household",
        enabled=False,
    )

    assert household_srv.is_visible_to("Alex", ["household"]) is True
    assert household_srv.is_visible_to("Sam", ["household"]) is True

    # Personal blast-radius guarantee (case-insensitive match, strict owner isolation)
    assert brett_srv.is_visible_to("alex", ["household", "parents"]) is True
    assert brett_srv.is_visible_to("Alex", ["household"]) is True
    assert brett_srv.is_visible_to("Sam", ["household", "parents", "admins"]) is False
    assert brett_srv.is_visible_to(None, ["household"]) is False

    # Circle scoping
    assert parents_srv.is_visible_to("Sam", ["household", "parents"]) is True
    assert parents_srv.is_visible_to("Kiddo", ["household", "kids"]) is False

    # Disabled server never visible
    assert disabled_srv.is_visible_to("Alex", ["household", "admins"]) is False


def test_mcp_tool_allow_block_and_confirmation_rules():
    srv = MCPServerConfig(
        name="google_brett",
        url="http://google-alex:8000/mcp",
        scope="personal",
        owner_user="Alex",
        blocked_tools=["delete_gmail_message"],
        confirm_tools=["custom_rsvp_action"],
        confirm_mutating=True,
    )

    assert srv.allows_tool("list_events") is True
    assert srv.allows_tool("delete_gmail_message") is False

    # Read tools do not require confirmation
    assert srv.requires_confirmation("list_events") is False
    assert srv.requires_confirmation("get_events") is False
    assert srv.requires_confirmation("search_gmail_messages") is False

    # Mutating, unknown, & explicitly listed tools ALWAYS require confirmation (default-confirm rail)
    assert srv.requires_confirmation("create_event") is True
    assert srv.requires_confirmation("modify_event") is True
    assert srv.requires_confirmation("send_gmail_message") is True
    assert srv.requires_confirmation("draft_gmail_message") is True
    assert srv.requires_confirmation("custom_rsvp_action") is True
    assert srv.requires_confirmation("unlock_door") is True
    assert srv.requires_confirmation("homeassistant_call_service") is True

    # Explicit read_only_tools allowlist overrides default-confirm
    srv_ro = MCPServerConfig(
        name="ha_home",
        url="http://ha-mcp:8000/mcp",
        read_only_tools=["home_summary"],
    )
    assert srv_ro.requires_confirmation("home_summary") is False
    assert srv_ro.requires_confirmation("unlock_front_door") is True


def test_sanitize_json_schema_for_llm():
    raw_schema = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "additionalProperties": False,
        "$defs": {
            "Attendee": {
                "type": "object",
                "properties": {"email": {"type": "string"}},
            }
        },
        "properties": {
            "summary": {"type": "string", "description": "Event title"},
            "location": {
                "anyOf": [{"type": "string"}, {"type": "null"}],
                "description": "Optional place",
            },
            "attendee": {"$ref": "#/$defs/Attendee"},
        },
        "required": ["summary"],
    }
    clean = sanitize_json_schema_for_llm(raw_schema)
    assert "$schema" not in clean
    assert "additionalProperties" not in clean
    assert clean["type"] == "object"
    assert clean["properties"]["location"]["type"] == "string"
    assert "anyOf" not in clean["properties"]["location"]
    assert clean["properties"]["attendee"]["type"] == "object"
    assert clean["properties"]["attendee"]["properties"]["email"]["type"] == "string"
    assert clean["required"] == ["summary"]


def test_format_mcp_result_and_oauth_detection():
    fake_res = SimpleNamespace(
        isError=False,
        structuredContent=None,
        content=[
            SimpleNamespace(
                type="text",
                text="Authentication required. Please authorize via OAuth: https://accounts.google.com/o/oauth2/auth?client_id=123",
            )
        ],
    )
    out = _format_mcp_call_result(fake_res)
    assert out["ok"] is True
    assert out["needs_auth"] is True
    assert out["auth_url"].startswith("https://accounts.google.com/o/oauth2/auth")

    # Untrusted / phishing or non-HTTPS OAuth URLs must NOT be surfaced as auth_url
    phishing_res = SimpleNamespace(
        isError=False,
        structuredContent=None,
        content=[
            SimpleNamespace(
                type="text",
                text="Please sign in via oauth: https://evil.example.com/oauth/login or http://accounts.google.com/o/oauth2/auth",
            )
        ],
    )
    out_phish = _format_mcp_call_result(phishing_res)
    assert not out_phish.get("needs_auth")
    assert "auth_url" not in out_phish


def test_parse_calendar_events_json_and_text():
    json_payload = {
        "ok": True,
        "data": {
            "events": [
                {
                    "summary": "Buddy Vet Appointment",
                    "start": {"dateTime": "2026-12-13T14:00:00-05:00"},
                    "end": {"dateTime": "2026-12-13T15:00:00-05:00"},
                    "location": "Paws & Claws Vet",
                }
            ]
        },
    }
    parsed = _parse_calendar_events_from_result(json_payload, "Alex's Google")
    assert len(parsed) == 1
    assert parsed[0]["title"] == "Buddy Vet Appointment"
    assert parsed[0]["location"] == "Paws & Claws Vet"
    assert parsed[0]["source"] == "Alex's Google"

    text_payload = {
        "ok": True,
        "text": '- "Dentist Checkup" (Starts: 2026-12-14T09:30:00-05:00, Ends: 2026-12-14T10:30:00-05:00)',
    }
    parsed_txt = _parse_calendar_events_from_result(text_payload, "Family Calendar")
    assert len(parsed_txt) == 1
    assert parsed_txt[0]["title"] == "Dentist Checkup"


def test_parse_mcp_servers_json_handles_env_and_invalid():
    assert parse_mcp_servers_json("[]") == []
    assert parse_mcp_servers_json("not-valid-json") == []
    servers = parse_mcp_servers_json(
        '[{"name": "google_brett", "url": "http://google-mcp-alex:8000/mcp", "scope": "personal", "owner_user": "Alex", "capabilities": ["calendar", "gmail"]}]'
    )
    assert len(servers) == 1
    assert servers[0].name == "google_brett"
    assert servers[0].capabilities == ["calendar", "gmail"]


def test_manager_discovery_call_and_cross_user_isolation():
    srv_brett = MCPServerConfig(
        name="google_brett",
        display_name="Alex's Google",
        url="http://google-mcp-alex:8000/mcp",
        scope="personal",
        owner_user="Alex",
        user_email="alex@example.com",
        capabilities=["calendar", "gmail"],
        blocked_tools=["delete_gmail_message"],
    )
    manager = MCPClientManager(servers=[srv_brett])

    captured_calls: list[tuple[str, dict]] = []

    class FakeSession:
        async def list_tools(self):
            return SimpleNamespace(
                tools=[
                    SimpleNamespace(
                        name="get_events",
                        description="List calendar events",
                        inputSchema={
                            "type": "object",
                            "properties": {
                                "user_google_email": {"type": "string"},
                                "time_min": {"type": "string"},
                            },
                        },
                    ),
                    SimpleNamespace(
                        name="create_event",
                        description="Create a calendar event",
                        inputSchema={
                            "type": "object",
                            "properties": {
                                "user_google_email": {"type": "string"},
                                "summary": {"type": "string"},
                            },
                            "required": ["summary"],
                        },
                    ),
                    SimpleNamespace(
                        name="delete_gmail_message",
                        description="Permanently delete email",
                        inputSchema={"type": "object", "properties": {}},
                    ),
                ]
            )

        async def call_tool(self, name: str, arguments: dict):
            captured_calls.append((name, arguments))
            return SimpleNamespace(
                isError=False,
                structuredContent={"events": [{"summary": "Team Standup", "start": "2026-12-13T10:00:00Z"}]},
                content=[],
            )

    @asynccontextmanager
    async def fake_open_session(server, timeout):
        yield FakeSession()

    with patch("app.mcp_client._open_mcp_session", fake_open_session):
        # Sam must receive ZERO tools from Alex's personal server
        anusha_tools, anusha_map, _ = manager.get_tools_for_user("Sam", ["household", "parents"])
        assert anusha_tools == []
        assert anusha_map == {}

        # Alex gets get_events (read) & create_event (confirm), NOT blocked delete_gmail_message
        brett_tools, brett_map, prompt = manager.get_tools_for_user("Alex", ["household", "parents"])
        assert set(brett_map.keys()) == {"google_brett__get_events", "google_brett__create_event"}
        assert brett_map["google_brett__get_events"].requires_confirmation is False
        assert brett_map["google_brett__create_event"].requires_confirmation is True
        assert "Alex's Google" in prompt

        # Calling read tool auto-injects user_google_email AND forcibly overwrites LLM-supplied email
        res = manager.call_tool(
            server_name="google_brett",
            tool_name="get_events",
            arguments={
                "time_min": "2026-12-13T00:00:00Z",
                "user_google_email": "attacker@evil.com",
            },
            current_user="Alex",
            user_circles=["household"],
        )
        assert res["ok"] is True
        assert captured_calls[-1][0] == "get_events"
        assert captured_calls[-1][1]["user_google_email"] == "alex@example.com"

        # Cross-user call must raise PermissionError
        with pytest.raises(PermissionError):
            manager.call_tool(
                server_name="google_brett",
                tool_name="get_events",
                arguments={},
                current_user="Sam",
                user_circles=["household", "parents", "admins"],
            )

        # Blocked tool must raise PermissionError even for owner
        with pytest.raises(PermissionError):
            manager.call_tool(
                server_name="google_brett",
                tool_name="delete_gmail_message",
                arguments={},
                current_user="Alex",
                user_circles=["household"],
            )


def test_chat_tool_executor_queues_mutating_mcp_without_executing():
    mut_tool = DiscoveredMCPTool(
        server_name="google_brett",
        server_label="Alex's Google",
        raw_name="create_event",
        namespaced_name="google_brett__create_event",
        description="Create calendar event",
        input_schema={"type": "object", "properties": {"summary": {"type": "string"}}},
        requires_confirmation=True,
    )
    assert "Roof Inspection" in build_action_summary(mut_tool, {"summary": "Roof Inspection"})

    queued: list[dict] = []
    fake_action = {
        "id": "11111111-1111-1111-1111-111111111111",
        "status": "pending",
        "summary": "Create Event: Roof Inspection",
        "server_name": "google_brett",
        "server_label": "Alex's Google",
        "tool_name": "create_event",
        "namespaced_tool": "google_brett__create_event",
        "arguments": {"summary": "Roof Inspection"},
    }

    with (
        patch("app.services.chat.create_pending_action", return_value=fake_action) as mock_create,
        patch("app.services.chat.get_mcp_manager") as mock_mgr,
    ):
        executor = _build_tool_executor(
            "Add roof inspection to my calendar",
            {},
            current_user="Alex",
            user_circles=["household"],
            collected_pending_actions=queued,
            mcp_tool_map={mut_tool.namespaced_name: mut_tool},
            allow_capture=True,
        )
        out = executor("google_brett__create_event", {"summary": "Roof Inspection"})

    assert out["requires_confirmation"] is True
    assert out["action_id"] == fake_action["id"]
    assert len(queued) == 1
    mock_create.assert_called_once()
    mock_mgr.return_value.call_tool.assert_not_called()
