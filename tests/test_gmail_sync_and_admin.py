"""Unit tests for incremental gmail-sync pre-filtering, admin connector guards, and metadata safety."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException

from app.auth import UserContext
from app.routers.connectors import (
    api_admin_disconnect_connector,
    api_admin_list_connectors,
    api_admin_test_connector,
)
from app.services import connectors
from app.services.gmail_sync import (
    should_keep_attachment,
    should_skip_gmail_message,
    strip_reply_quotes,
)


def test_gmail_prefilter_drops_noise_and_keeps_valuable_emails():
    # Newsletters / bulk / auto-submitted / promo categories / OTP codes -> SKIP
    assert should_skip_gmail_message({"List-Unsubscribe": "<mailto:unsub@news.test>"}, ["INBOX"])[0] is True
    assert should_skip_gmail_message({"Precedence": "bulk"}, ["INBOX"])[0] is True
    assert should_skip_gmail_message({"Auto-Submitted": "auto-replied"}, ["INBOX"])[0] is True
    assert should_skip_gmail_message({"Subject": "Weekly Sale"}, ["CATEGORY_PROMOTIONS"], drop_promotions=True)[0] is True
    assert should_skip_gmail_message({"Subject": "Your one-time PIN code is 123456"}, ["INBOX"])[0] is True
    assert should_skip_gmail_message({"Subject": "Your verification code"}, ["INBOX"])[0] is True

    # Explicit opt-in with drop_promotions=False allows promo categories
    assert should_skip_gmail_message({"Subject": "Safeway Weekly Deals"}, ["CATEGORY_PROMOTIONS"], drop_promotions=False)[0] is False

    # Valuable household emails -> KEEP
    assert should_skip_gmail_message({"From": "clinic@vet.test", "Subject": "Buddy Vaccination Receipt"}, ["INBOX"]) == (False, "")
    assert should_skip_gmail_message({"From": "billing@utility.test", "Subject": "December Electric Statement"}, ["INBOX"]) == (False, "")


def test_attachment_filter_drops_tiny_inline_sigs_and_keeps_real_files():
    tiny_inline = {
        "filename": "logo.png",
        "mimeType": "image/png",
        "body": {"size": 4096},
        "headers": [{"name": "Content-Disposition", "value": "inline"}],
    }
    tiny_pixel = {
        "filename": "pixel.gif",
        "mimeType": "image/gif",
        "body": {"size": 120},
        "headers": [],
    }
    real_pdf = {
        "filename": "vet-invoice.pdf",
        "mimeType": "application/pdf",
        "body": {"size": 120_000},
        "headers": [{"name": "Content-Disposition", "value": "attachment"}],
    }
    real_photo = {
        "filename": "receipt.jpg",
        "mimeType": "image/jpeg",
        "body": {"size": 250_000},
        "headers": [],
    }
    assert should_keep_attachment(tiny_inline) is False
    assert should_keep_attachment(tiny_pixel) is False
    assert should_keep_attachment(real_pdf) is True
    assert should_keep_attachment(real_photo) is True


def test_strip_reply_quotes_saves_tokens():
    raw = (
        "Thanks, I confirmed the plumber appointment for Tuesday at 9am.\n\n"
        "> Old quoted line 1\n"
        "> Old quoted line 2\n"
        "On Mon, Dec 21, 2026 at 10:00 AM Bob wrote:\n"
        "Previous thread text that should be stripped."
    )
    cleaned = strip_reply_quotes(raw)
    assert "confirmed the plumber appointment" in cleaned
    assert "Old quoted line" not in cleaned
    assert "Previous thread text" not in cleaned


def test_admin_connector_routes_enforce_admin_only_403():
    non_admin = UserContext(username="Sam", circles=["household"], is_admin=False, auth_mode="cloudflare")
    admin = UserContext(username="Brett", circles=["household", "admins"], is_admin=True, auth_mode="cloudflare")

    with pytest.raises(HTTPException) as exc1:
        api_admin_list_connectors(user=non_admin)
    assert exc1.value.status_code == 403

    with pytest.raises(HTTPException) as exc2:
        api_admin_test_connector("Sam", "google", user=non_admin)
    assert exc2.value.status_code == 403

    with pytest.raises(HTTPException) as exc3:
        api_admin_disconnect_connector("Sam", "google", user=non_admin)
    assert exc3.value.status_code == 403

    with patch("app.routers.connectors.list_all_connectors_admin", return_value=[{"username": "Sam", "provider": "google"}]):
        res = api_admin_list_connectors(user=admin)
    assert res == [{"username": "Sam", "provider": "google"}]


def test_list_all_connectors_admin_never_exposes_tokens():
    fake_conn = MagicMock()
    fake_conn.__enter__.return_value = fake_conn
    fake_conn.execute.return_value.fetchall.return_value = [
        {
            "username": "Sam",
            "provider": "google",
            "status": "connected",
            "account_email": "sam@example.com",
            "account_name": "Sam",
            "scopes": ["openid", "email"],
            "config": {"sync_enabled": False},
            "sync_cursor": {},
            "expires_at": None,
            "updated_at": None,
        }
    ]
    with patch("app.services.connectors.get_conn", return_value=fake_conn):
        rows = connectors.list_all_connectors_admin()
    sql_executed = fake_conn.execute.call_args[0][0]
    assert "encrypted_tokens" not in sql_executed
    assert len(rows) == 1
    assert "encrypted_tokens" not in rows[0]
    assert rows[0]["config"]["gmail_label"] == "Krakari"
