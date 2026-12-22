"""Unit tests for per-user Daily Digest, real-time reminders, ntfy/Email/WebPush, and signed actions."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import app
from app.services.notifications import (
    create_action_token,
    dispatch_to_user,
    execute_signed_action,
    process_due_notifications,
    render_daily_digest,
    send_ntfy,
    verify_action_token,
)


def test_signed_action_token_roundtrip_and_tamper_rejection(monkeypatch):
    monkeypatch.setenv("NOTIFICATION_ACTION_SECRET", "unit-test-hmac-secret-key")
    get_settings.cache_clear()
    try:
        tok = create_action_token(username="Sam", action="pantry_finished", target_id="item-123")
        decoded = verify_action_token(tok)
        assert decoded is not None
        assert decoded["u"] == "Sam"
        assert decoded["a"] == "pantry_finished"
        assert decoded["id"] == "item-123"

        # Tampered signature must be rejected
        body, sig = tok.split(".", 1)
        bad_sig = ("A" if sig[0] != "A" else "B") + sig[1:]
        assert verify_action_token(f"{body}.{bad_sig}") is None
        assert verify_action_token("not-a-valid-token") is None
    finally:
        get_settings.cache_clear()


def test_execute_signed_action_pantry_finished_and_task_complete(monkeypatch):
    monkeypatch.setenv("NOTIFICATION_ACTION_SECRET", "unit-test-hmac-secret-key")
    get_settings.cache_clear()
    try:
        pantry_tok = create_action_token(username="Sam", action="pantry_finished", target_id=str(uuid4()))
        with (
            patch("app.services.notifications.resolve_user_circles", return_value=["household", "parents"]),
            patch("app.services.kitchen_pantry.update_pantry_item", return_value={"name": "Raspberries", "status": "out"}) as mock_pantry,
        ):
            res = execute_signed_action(pantry_tok)
            assert res["ok"] is True
            assert "Raspberries" in res["message"]
            assert mock_pantry.call_args.args[1] == {"status": "out"}

        task_tok = create_action_token(username="Alex", action="task_complete", target_id=str(uuid4()))
        with (
            patch("app.services.notifications.resolve_user_circles", return_value=["household", "admins"]),
            patch("app.services.tasks.update_task", return_value={"title": "Order furnace filter", "status": "done"}) as mock_task,
        ):
            res2 = execute_signed_action(task_tok)
            assert res2["ok"] is True
            assert "Order furnace filter" in res2["message"]
            assert mock_task.call_args.args[1].status == "done"
    finally:
        get_settings.cache_clear()


def test_render_daily_digest_includes_one_tap_action_pills_and_respects_toggles(monkeypatch):
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://brain.example.com")
    monkeypatch.setenv("NOTIFICATION_ACTION_SECRET", "unit-test-hmac-secret-key")
    get_settings.cache_clear()
    try:
        insights = {
            "calendar_today": [{"summary": "Buddy Vet Follow-up", "start": "10:00 AM"}],
            "open_tasks": [{"id": str(uuid4()), "title": "Buy furnace filter", "due_at": "2026-12-15"}],
            "expiring_pantry": [{"id": str(uuid4()), "name": "Raspberries", "days_until_expiry": 1}],
            "upcoming": [{"title": "Car Inspection", "date_label": "In 12 days"}],
        }
        prefs = {
            "include_calendar": True,
            "include_tasks": True,
            "include_pantry": True,
            "include_upcoming": False,
        }
        rendered = render_daily_digest("Sam", prefs, insights)
        assert rendered["has_items"] is True
        assert rendered["click_url"] == "https://brain.example.com/?briefing=today"
        assert "https://brain.example.com/?briefing=today" in rendered["html"]
        assert "Raspberries" in rendered["html"]
        assert "I finished this" in rendered["html"]
        assert "Buy furnace filter" in rendered["html"]
        assert "Mark done" in rendered["html"]
        assert "Car Inspection" not in rendered["html"]
        assert any("Finished Raspberries" in a for a in rendered["ntfy_actions"])
        assert any("Done: Buy furnace filter" in a for a in rendered["ntfy_actions"])
    finally:
        get_settings.cache_clear()


def test_send_ntfy_and_dispatch_to_user_multi_channel(monkeypatch):
    monkeypatch.setenv("NTFY_BASE_URL", "http://ntfy.monitoring.svc.cluster.local")
    get_settings.cache_clear()
    try:
        mock_resp = MagicMock()
        mock_resp.raise_for_status.return_value = None
        with patch("app.services.notifications.httpx.post", return_value=mock_resp) as mock_post:
            send_ntfy(
                topic="family-alex",
                title="Family Brain Daily Briefing — Monday 🍓",
                message="Hello",
                priority=4,
                tags=["bell"],
                actions=["http, Finished Raspberries 🍓, https://brain.example.com/api/notifications/action?token=abc, method=POST"],
            )
            assert mock_post.called
            url = mock_post.call_args.args[0]
            assert url == "http://ntfy.monitoring.svc.cluster.local/family-alex"
            assert mock_post.call_args.kwargs["follow_redirects"] is False
            sent_headers = mock_post.call_args.kwargs["headers"]
            assert sent_headers["Title"] == "Family Brain Daily Briefing - Monday"
            assert all(ord(c) < 128 for v in sent_headers.values() for c in v)

        prefs = {
            "ntfy_enabled": True,
            "ntfy_topic": "family-alex",
            "email_enabled": True,
            "email_address": "alex@example.com",
            "webpush_enabled": False,
        }
        with (
            patch("app.services.notifications.send_ntfy") as m_ntfy,
            patch("app.services.notifications.send_email") as m_email,
            patch("app.services.notifications._log_delivery"),
        ):
            results = dispatch_to_user(
                username="Alex",
                kind="daily_digest",
                title="Morning Briefing",
                text_body="All clear",
                html_body="<p>All clear</p>",
                prefs=prefs,
            )
        assert results == {"ntfy": "sent", "email": "sent"}
        assert m_ntfy.call_count == 1
        assert m_email.call_count == 1
    finally:
        get_settings.cache_clear()


def test_process_due_notifications_dispatches_reminder_and_scheduled_digest():
    task_id = str(uuid4())
    # 13:00 UTC = 08:00 America/New_York (EST) -> past 07:30 digest_time!
    now_utc = datetime(2026, 12, 15, 13, 0, 0, tzinfo=timezone.utc)

    @contextmanager
    def fake_conn():
        conn = MagicMock()

        def _exec(sql, params=None):
            res = MagicMock()
            s = str(sql)
            if "FROM tasks" in s:
                res.fetchall.return_value = [
                    {
                        "id": task_id,
                        "title": "Pay property tax",
                        "notes": "County portal",
                        "due_at": now_utc,
                        "priority": "high",
                        "assignee": "Alex",
                        "owner_user": "Alex",
                        "visibility": "parents",
                    }
                ]
            elif "FROM user_notification_preferences" in s:
                res.fetchall.return_value = [
                    {
                        "username": "Sam",
                        "digest_enabled": True,
                        "digest_time": "07:30",
                        "timezone": "America/New_York",
                        "digest_days": ["mon", "tue", "wed", "thu", "fri", "sat", "sun"],
                        "last_digest_sent_on": None,
                    }
                ]
            else:
                res.fetchall.return_value = []
            return res

        conn.execute.side_effect = _exec
        yield conn

    with (
        patch("app.services.notifications.get_conn", fake_conn),
        patch("app.services.notifications.get_user_preferences", return_value={"reminders_enabled": True, "ntfy_enabled": True, "ntfy_topic": "family-alex"}),
        patch("app.services.notifications.list_household_members", return_value=[{"username": "Sam", "active": True}]),
        patch("app.services.notifications.dispatch_to_user", return_value={"ntfy": "sent"}) as mock_dispatch,
        patch("app.services.notifications.send_user_digest_now", return_value={"results": {"ntfy": "sent"}}) as mock_digest,
    ):
        summary = process_due_notifications(now_utc=now_utc)

    assert summary == {"reminders_sent": 1, "digests_sent": 1}
    assert mock_dispatch.call_count == 1
    assert mock_digest.call_count == 1


def test_migration_008_and_notification_routes_mounted():
    root = Path(__file__).resolve().parents[1]
    sql_path = root / "migrations" / "008_notifications_and_preferences.sql"
    rev_path = root / "alembic" / "versions" / "008_notifications_and_preferences.py"
    assert sql_path.is_file()
    assert rev_path.is_file()
    sql = sql_path.read_text(encoding="utf-8")
    assert "user_notification_preferences" in sql
    assert "push_subscriptions" in sql
    assert "notification_deliveries" in sql

    paths = set(app.openapi()["paths"].keys())
    for expected in (
        "/api/notifications/preferences",
        "/api/notifications/push/subscribe",
        "/api/notifications/test",
        "/api/notifications/digest/send-now",
        "/api/notifications/deliveries",
        "/api/notifications/action",
    ):
        assert expected in paths, f"Missing route {expected}"

    client = TestClient(app)
    bad = client.get("/api/notifications/action?token=invalid-token-1234567890", headers={"Accept": "application/json"})
    assert bad.status_code == 400


def test_send_user_digest_now_unpacks_resolve_user_circles():
    from app.services.notifications import send_user_digest_now

    with (
        patch("app.services.notifications.get_user_preferences", return_value={"daily_digest_enabled": True}),
        patch("app.services.notifications.resolve_user_circles", return_value=(["household", "parents"], True)),
        patch("app.services.notifications.get_insights", return_value={"upcoming": [], "low_pantry": []}) as mock_insights,
        patch(
            "app.services.notifications.render_daily_digest",
            return_value={
                "subject": "Daily Digest",
                "text": "Nothing due.",
                "html": "<p>Nothing due.</p>",
                "click_url": "https://brain.example.com/",
                "ntfy_actions": [],
                "has_items": False,
            },
        ),
        patch("app.services.notifications.dispatch_to_user", return_value={"ntfy": "skipped"}),
    ):
        res = send_user_digest_now("Alex")

    assert res["subject"] == "Daily Digest"
    mock_insights.assert_called_once_with(current_user="Alex", user_circles=["household", "parents"])


def test_every_sql_migration_has_alembic_revision():
    root = Path(__file__).resolve().parents[1]
    sql_stems = sorted(p.stem for p in (root / "migrations").glob("*.sql"))
    alembic_stems = sorted(p.stem for p in (root / "alembic" / "versions").glob("*.py"))
    missing = [s for s in sql_stems if s not in alembic_stems]
    assert not missing, f"SQL migrations missing Alembic revisions: {missing}"

