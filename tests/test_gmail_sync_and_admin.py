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


def test_admin_shared_connector_routes_enforce_admin_only_403():
    from app.routers.connectors import (
        AdminConnectorConfigPatch,
        api_admin_connect_shared_provider,
        api_admin_disconnect_connector_by_id,
        api_admin_sync_connector_now,
        api_admin_test_connector_by_id,
        api_admin_update_connector_config,
    )

    non_admin = UserContext(username="Sam", circles=["household"], is_admin=False, auth_mode="cloudflare")
    fake_req = MagicMock()
    fake_req.headers = {}
    fake_req.url.scheme = "https"
    fake_req.url.netloc = "dev.krakari.com"

    with pytest.raises(HTTPException) as exc1:
        api_admin_connect_shared_provider("google", fake_req, scope="parents", user=non_admin)
    assert exc1.value.status_code == 403

    with pytest.raises(HTTPException) as exc2:
        api_admin_update_connector_config("00000000-0000-0000-0000-000000000001", AdminConnectorConfigPatch(scope="parents"), user=non_admin)
    assert exc2.value.status_code == 403

    with pytest.raises(HTTPException) as exc3:
        api_admin_sync_connector_now("00000000-0000-0000-0000-000000000001", user=non_admin)
    assert exc3.value.status_code == 403

    with pytest.raises(HTTPException) as exc4:
        api_admin_test_connector_by_id("00000000-0000-0000-0000-000000000001", user=non_admin)
    assert exc4.value.status_code == 403

    with pytest.raises(HTTPException) as exc5:
        api_admin_disconnect_connector_by_id("00000000-0000-0000-0000-000000000001", user=non_admin)
    assert exc5.value.status_code == 403


def test_shared_google_oauth_state_and_multi_account_briefing_and_tools(monkeypatch):
    from contextlib import contextmanager
    from urllib.parse import parse_qs, urlparse
    from app.config import get_settings
    from app.services.app_settings import clear_settings_cache
    from app.services.google_connector import (
        CONNECTOR_SERVER_NAME,
        call_connector_tool,
        get_connector_tools_for_user,
        get_google_calendar_today,
    )

    monkeypatch.setenv("PUBLIC_BASE_URL", "https://dev.krakari.com")
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_ID", "cid-shared")
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_SECRET", "csec-shared")
    monkeypatch.setenv("NOTIFICATION_ACTION_SECRET", "unit-test-shared-hmac")
    monkeypatch.setenv("APP_ENCRYPTION_KEY", "unit-test-shared-vault")
    get_settings.cache_clear()
    clear_settings_cache()

    try:
        auth_url = connectors.build_authorize_url(
            username="Brett",
            provider="google",
            scope="parents",
            label="Family Shared Email",
            return_to="/admin",
        )
        qs = parse_qs(urlparse(auth_url).query)
        assert qs["prompt"] == ["select_account consent"]
        state = qs["state"][0]

        # Non-admin must be blocked from completing a shared-scope OAuth callback
        with pytest.raises(ValueError, match="Admin privileges required"):
            connectors.complete_oauth_callback(
                username="Brett", provider="google", code="abc", state=state, is_admin=False
            )

        # Admin completes shared callback cleanly and redirects back to /admin
        tok_resp = MagicMock(status_code=200)
        tok_resp.json.return_value = {
            "access_token": "ya29.shared-tok",
            "refresh_token": "1//shared-ref",
            "expires_in": 3600,
            "scope": "openid email",
        }
        info_resp = MagicMock(status_code=200)
        info_resp.json.return_value = {"email": "family@example.com", "name": "Family"}

        @contextmanager
        def fake_conn():
            yield MagicMock()

        with (
            patch("app.services.connectors.httpx.post", return_value=tok_resp),
            patch("app.services.connectors.httpx.get", return_value=info_resp),
            patch("app.services.connectors.get_conn", fake_conn),
        ):
            cb = connectors.complete_oauth_callback(
                username="Brett", provider="google", code="abc", state=state, is_admin=True
            )
            assert cb["scope"] == "parents"
            assert cb["label"] == "Family Shared Email"
            assert cb["return_to"] == "/admin"
            assert cb["account_email"] == "family@example.com"

        # Multi-account briefing + tool fan-out across personal & shared accounts
        personal_pair = ("tok-personal", {"id": "1", "scope": "personal", "account_email": "wife@example.com"})
        shared_pair = (
            "tok-shared",
            {"id": "2", "scope": "parents", "label": "Family Shared", "account_email": "family@example.com"},
        )
        with (
            patch("app.services.google_connector.get_valid_access_token", return_value=personal_pair),
            patch("app.services.google_connector.get_shared_connector_tokens", return_value=[shared_pair]),
        ):
            tools, _, prompt = get_connector_tools_for_user("Wife", user_circles=["household", "parents"])
            assert len(tools) == 5
            assert "wife@example.com" in prompt
            assert "family@example.com" in prompt
            assert "Shared [parents]" in prompt

            def _fake_cal_get(url, headers=None, **kwargs):
                resp = MagicMock(status_code=200)
                if headers["Authorization"] == "Bearer tok-personal":
                    resp.json.return_value = {
                        "items": [{"id": "p1", "summary": "Personal Dentist", "start": {"dateTime": "2026-12-26T09:00:00Z"}}]
                    }
                else:
                    resp.json.return_value = {
                        "items": [{"id": "s1", "summary": "Family Dinner", "start": {"dateTime": "2026-12-26T18:00:00Z"}}]
                    }
                return resp

            with patch("app.services.google_connector.httpx.get", side_effect=_fake_cal_get):
                ev_today = get_google_calendar_today("Wife", user_circles=["household", "parents"])
                titles = [e["title"] for e in ev_today]
                assert titles == ["Personal Dentist", "Family Dinner"]
                assert ev_today[1]["source"] == "Family Shared (family@example.com)"

                # Targeting account="shared" returns only the shared account's events
                tool_res = call_connector_tool(
                    server_name=CONNECTOR_SERVER_NAME,
                    tool_name="list_calendar_events",
                    arguments={"account": "shared"},
                    current_user="Wife",
                    user_circles=["household", "parents"],
                )
                assert tool_res["ok"] is True
                assert [e["summary"] for e in tool_res["events"]] == ["Family Dinner"]
                assert tool_res["events"][0]["account_email"] == "family@example.com"
    finally:
        get_settings.cache_clear()
        clear_settings_cache()


def test_google_calendar_and_gmail_deep_links_extract_direct_and_fallback_urls():
    from app.services.google_connector import (
        CONNECTOR_SERVER_NAME,
        build_gmail_message_url,
        call_connector_tool,
        get_google_calendar_today,
    )

    assert (
        build_gmail_message_url("18f9abc", "family@example.com")
        == "https://mail.google.com/mail/?authuser=family%40example.com#all/18f9abc"
    )

    cal_resp = MagicMock(status_code=200)
    cal_resp.json.return_value = {
        "items": [
            {
                "id": "flt1",
                "summary": "Flight to Denver (UA 412)",
                "start": {"dateTime": "2026-12-27T14:00:00Z"},
                "htmlLink": "https://www.google.com/calendar/event?eid=flt1",
                "source": {
                    "title": "Gmail",
                    "url": "https://mail.google.com/mail?extsrc=cal&plid=ACUX6D123",
                },
            },
            {
                "id": "dent1",
                "summary": "Maya Dental Checkup",
                "start": {"dateTime": "2026-12-27T17:00:00Z"},
                "htmlLink": "https://www.google.com/calendar/event?eid=dent1",
            },
        ]
    }
    shared_pair = (
        "tok-shared",
        {"id": "2", "scope": "parents", "label": "Family", "account_email": "family@example.com"},
    )
    with (
        patch("app.services.google_connector.get_valid_access_token", return_value=None),
        patch("app.services.google_connector.get_shared_connector_tokens", return_value=[shared_pair]),
        patch("app.services.google_connector.httpx.get", return_value=cal_resp),
    ):
        evs = get_google_calendar_today("Brett", user_circles=["household", "parents"])
        assert len(evs) == 2
        # Flight event from Gmail gets direct email link with authuser
        assert evs[0]["has_direct_email"] is True
        assert evs[0]["email_url"] == "https://mail.google.com/mail?extsrc=cal&plid=ACUX6D123&authuser=family%40example.com"
        assert evs[0]["html_link"] == "https://www.google.com/calendar/event?eid=flt1"
        # Regular calendar event gets authuser-scoped Gmail search fallback
        assert evs[1]["has_direct_email"] is False
        assert evs[1]["email_url"].startswith("https://mail.google.com/mail/?authuser=family%40example.com#search/")

    # read_gmail_message returns thread-based gmail_url
    gmail_resp = MagicMock(status_code=200)
    gmail_resp.json.return_value = {
        "id": "msg123",
        "threadId": "thr456",
        "payload": {
            "mimeType": "text/plain",
            "headers": [{"name": "Subject", "value": "United Flight Confirmation"}],
            "body": {"data": "Q29uZmlybWF0aW9uIEFCQzEyMw=="},
        },
    }
    with (
        patch("app.services.google_connector.get_valid_access_token", return_value=None),
        patch("app.services.google_connector.get_shared_connector_tokens", return_value=[shared_pair]),
        patch("app.services.google_connector.httpx.get", return_value=gmail_resp),
    ):
        read_res = call_connector_tool(
            server_name=CONNECTOR_SERVER_NAME,
            tool_name="read_gmail_message",
            arguments={"message_id": "msg123"},
            current_user="Brett",
            user_circles=["household", "parents"],
        )
        assert read_res["ok"] is True
        assert read_res["gmail_url"] == "https://mail.google.com/mail/?authuser=family%40example.com#all/thr456"


def test_in_app_email_lookup_extracts_flight_query_and_returns_plain_text_only():
    import base64
    from app.services.google_connector import (
        _build_event_email_query,
        lookup_gmail_for_user,
        read_gmail_message_for_user,
    )

    assert _build_event_email_query({"summary": "Flight to Washington, DC (DL 1872)"}) == '"DL 1872" OR DL1872'
    assert (
        _build_event_email_query(
            {"summary": "Hotel check-in", "description": "Confirmation: AB12CD3\nCheck-in 3pm"}
        )
        == "AB12CD3"
    )
    assert _build_event_email_query({"summary": "Stay at Grand Hotel"}) == "Grand Hotel"

    html_payload = (
        "<html><head><style>.x{color:red}</style><script>alert(1)</script></head>"
        '<body><p onclick="evil()">Flight DL 1872 confirmed</p>'
        '<a href="javascript:alert(2)">Bad</a>'
        '<a href="https://delta.com/checkin">Check in</a></body></html>'
    )
    b64_html = base64.urlsafe_b64encode(html_payload.encode("utf-8")).decode("ascii")

    list_resp = MagicMock(status_code=200)
    list_resp.json.return_value = {"messages": [{"id": "msg_flight_1"}]}

    meta_resp = MagicMock(status_code=200)
    meta_resp.json.return_value = {
        "id": "msg_flight_1",
        "threadId": "thr_flight_1",
        "snippet": "Your Delta flight DL 1872 &amp; itinerary",
        "payload": {
            "headers": [
                {"name": "Subject", "value": "Your Delta Flight Receipt (DL 1872)"},
                {"name": "From", "value": "Delta Air Lines <no-reply@delta.com>"},
                {"name": "Date", "value": "Mon, 26 Dec 2026 10:00:00 -0500"},
            ]
        },
    }

    full_resp = MagicMock(status_code=200)
    full_resp.json.return_value = {
        "id": "msg_flight_1",
        "threadId": "thr_flight_1",
        "snippet": "Your Delta flight DL 1872 &amp; itinerary",
        "payload": {
            "mimeType": "multipart/mixed",
            "headers": [
                {"name": "Subject", "value": "Your Delta Flight Receipt (DL 1872)"},
                {"name": "From", "value": "Delta Air Lines <no-reply@delta.com>"},
                {"name": "To", "value": "family@example.com"},
                {"name": "Date", "value": "Mon, 26 Dec 2026 10:00:00 -0500"},
            ],
            "parts": [
                {"mimeType": "text/html", "body": {"data": b64_html}},
                {"mimeType": "application/pdf", "filename": "itinerary.pdf", "body": {"size": 24576}},
            ],
        },
    }

    shared_pair = (
        "tok-shared",
        {"id": "c-s", "scope": "household", "label": "Family Email", "account_email": "family@example.com"},
    )

    with (
        patch("app.services.google_connector.get_valid_access_token", return_value=None),
        patch("app.services.google_connector.get_shared_connector_tokens", return_value=[shared_pair]),
        patch("app.services.google_connector.httpx.get", side_effect=[list_resp, meta_resp, full_resp]),
    ):
        res = lookup_gmail_for_user(
            "Anusha",
            query='"DL 1872" OR DL1872',
            account="family@example.com",
            user_circles=["household", "parents"],
        )

    assert res["ok"] is True
    assert len(res["matches"]) == 1
    active = res["active_message"]
    assert active is not None
    assert active["subject"] == "Your Delta Flight Receipt (DL 1872)"
    assert active["snippet"] == "Your Delta flight DL 1872 & itinerary"
    assert "Flight DL 1872 confirmed" in active["body_text"]
    assert "alert(1)" not in active["body_text"]
    assert "<script>" not in active["body_text"]
    assert "body_html" not in active
    assert active["attachments"] == [{"filename": "itinerary.pdf", "mime_type": "application/pdf", "size": 24576}]

    # Rejects invalid message IDs (path traversal guard)
    bad = read_gmail_message_for_user("Anusha", message_id="../etc/passwd", user_circles=["household"])
    assert bad["ok"] is False


def test_google_email_viewer_routes_enforce_auth_and_return_payload():
    from fastapi import Response
    from app.auth import UserContext
    from app.routers.connectors import api_lookup_google_email, api_read_google_email

    user = UserContext(username="Anusha", circles=["household", "parents"])
    fake_lookup = {
        "ok": True,
        "query_used": '"DL 1872" OR DL1872',
        "account_email": "family@example.com",
        "matches": [],
        "active_message": None,
    }
    resp = Response()
    with patch("app.routers.connectors.lookup_gmail_for_user", return_value=fake_lookup) as mock_lookup:
        out = api_lookup_google_email(
            response=resp,
            q='"DL 1872" OR DL1872',
            fallback_q="Flight to Washington, DC",
            account="family@example.com",
            max_results=5,
            user=user,
        )
        assert out == fake_lookup
        assert resp.headers.get("cache-control") == "no-store"
        mock_lookup.assert_called_once_with(
            "Anusha",
            query='"DL 1872" OR DL1872',
            fallback_query="Flight to Washington, DC",
            account="family@example.com",
            max_results=5,
            user_circles=["household", "parents"],
        )

    read_resp = Response()
    with patch("app.routers.connectors.read_gmail_message_for_user", return_value={"ok": False, "error": "Email not found."}):
        with pytest.raises(HTTPException) as exc:
            api_read_google_email(message_id="missing123", response=read_resp, account=None, user=user)
        assert exc.value.status_code == 404
        assert read_resp.headers.get("cache-control") == "no-store"


def test_gmail_prefilter_skips_draft_spam_trash_and_sent():
    assert should_skip_gmail_message({"Subject": "Draft note"}, ["DRAFT"]) == (True, "system_draft")
    assert should_skip_gmail_message({"Subject": "Win prize"}, ["SPAM"]) == (True, "system_spam")
    assert should_skip_gmail_message({"Subject": "Old receipt"}, ["TRASH"]) == (True, "system_trash")
    assert should_skip_gmail_message({"Subject": "Re: Dinner"}, ["SENT"]) == (True, "sent_mail")
    # Default sync_mode is label_and_review and invalid sync_mode raises ValueError
    cfg = connectors.default_connector_config("google")
    assert cfg["sync_mode"] == "label_and_review"
    with pytest.raises(ValueError):
        connectors._apply_config_patch("google", {}, {"sync_mode": "invalid_mode"})


def test_gmail_sync_label_only_fails_closed_when_label_missing():
    from app.services.gmail_sync import _sync_gmail_for_token_pair

    prof_resp = MagicMock(status_code=200)
    prof_resp.json.return_value = {"historyId": "9001"}
    labels_resp = MagicMock(status_code=200)
    labels_resp.json.return_value = {"labels": [{"id": "INBOX", "name": "INBOX"}]}

    row = {
        "id": "00000000-0000-0000-0000-000000000010",
        "username": "Brett",
        "scope": "personal",
        "account_email": "brett@example.com",
        "config": {"sync_enabled": True, "sync_mode": "label_only", "gmail_label": "Krakari"},
        "sync_cursor": {"history_id": "8900"},
    }
    saved_cursors: list[dict] = []

    with (
        patch("app.services.gmail_sync.httpx.get", side_effect=[prof_resp, labels_resp]) as mock_get,
        patch("app.services.gmail_sync._save_cursor", side_effect=lambda _r, _u, c: saved_cursors.append(dict(c))),
    ):
        res = _sync_gmail_for_token_pair("tok", row, fallback_username="Brett", force=True)

    assert res["ok"] is True
    assert res["skipped"] == "label_not_found"
    assert res["ingested"] == 0
    assert mock_get.call_count == 2  # Never called /history or /messages!
    assert "Krakari" in (saved_cursors[-1]["last_error"] or "")


def test_gmail_sync_two_lane_review_and_manual_label_added():
    import base64
    from app.services.gmail_sync import _sync_gmail_for_token_pair

    prof_resp = MagicMock(status_code=200)
    prof_resp.json.return_value = {"historyId": "9100"}
    labels_resp = MagicMock(status_code=200)
    labels_resp.json.return_value = {"labels": [{"id": "Label_Krakari", "name": "Krakari"}]}
    hist_resp = MagicMock(status_code=200)
    hist_resp.json.return_value = {
        "historyId": "9100",
        "history": [
            {"labelsAdded": [{"message": {"id": "msg_labeled"}}]},
            {"messagesAdded": [{"message": {"id": "msg_relevant"}}, {"message": {"id": "msg_noise"}}]},
        ],
    }

    meta_labeled = MagicMock(status_code=200)
    meta_labeled.json.return_value = {
        "id": "msg_labeled",
        "threadId": "thr_1",
        "labelIds": ["INBOX", "Label_Krakari"],
        "snippet": "Plumber quote attached",
        "payload": {"headers": [{"name": "From", "value": "joe@plumbing.test"}, {"name": "Subject", "value": "Water Heater Quote"}]},
    }
    b64_body = base64.urlsafe_b64encode(b"Hi Brett, here is the water heater replacement quote for $1,800.").decode("ascii")
    full_labeled = MagicMock(status_code=200)
    full_labeled.json.return_value = {
        "id": "msg_labeled",
        "threadId": "thr_1",
        "snippet": "Plumber quote attached",
        "payload": {
            "mimeType": "text/plain",
            "headers": [
                {"name": "From", "value": "joe@plumbing.test"},
                {"name": "Subject", "value": "Water Heater Quote"},
                {"name": "Date", "value": "Sat, 26 Dec 2026 12:00:00 -0500"},
            ],
            "body": {"data": b64_body},
        },
    }

    meta_relevant = MagicMock(status_code=200)
    meta_relevant.json.return_value = {
        "id": "msg_relevant",
        "threadId": "thr_2",
        "labelIds": ["INBOX"],
        "snippet": "Reminder: Oakridge permission slip due Friday",
        "payload": {"headers": [{"name": "From", "value": "office@oakridge.edu"}, {"name": "Subject", "value": "Field Trip Permission Slip"}]},
    }
    meta_noise = MagicMock(status_code=200)
    meta_noise.json.return_value = {
        "id": "msg_noise",
        "threadId": "thr_3",
        "labelIds": ["INBOX"],
        "snippet": "Your package was delivered to your porch",
        "payload": {"headers": [{"name": "From", "value": "ship@store.test"}, {"name": "Subject", "value": "Package Delivered"}]},
    }

    row = {
        "id": "00000000-0000-0000-0000-000000000011",
        "username": "Brett",
        "scope": "household",
        "label": "Family Email",
        "account_email": "family@example.com",
        "config": {"sync_enabled": True, "sync_mode": "label_and_review", "gmail_label": "Krakari"},
        "sync_cursor": {"history_id": "9000"},
    }
    inserted_suggestions: list[dict] = []

    def fake_classify(sender, subject, snippet):
        if "Permission Slip" in subject:
            return {"relevant": True, "category": "school", "reason": "School permission slip deadline"}
        return {"relevant": False, "category": "other", "reason": "Routine delivery ping"}

    with (
        patch(
            "app.services.gmail_sync.httpx.get",
            side_effect=[prof_resp, labels_resp, hist_resp, meta_labeled, full_labeled, meta_relevant, meta_noise],
        ),
        patch("app.services.gmail_sync._already_ingested", return_value=False),
        patch("app.services.gmail_sync._already_suggested", return_value=False),
        patch("app.services.gmail_sync._classify_email_relevance", side_effect=fake_classify),
        patch("app.services.gmail_sync.ingest_note", return_value=MagicMock(document_id="doc-1")) as mock_ingest,
        patch("app.services.gmail_sync._emit_domain_event"),
        patch("app.services.gmail_sync._insert_suggestion", side_effect=lambda **kw: inserted_suggestions.append(kw) or True),
        patch("app.services.gmail_sync._save_cursor"),
    ):
        res = _sync_gmail_for_token_pair("tok", row, fallback_username="Brett", force=True)

    assert res["ok"] is True
    assert res["mode"] == "label_and_review"
    assert res["ingested"] == 1
    assert res["suggested"] == 1
    assert res["skipped"] == 1
    assert res["skip_reasons"] == {"triage_irrelevant": 1}
    assert mock_ingest.call_count == 1
    assert len(inserted_suggestions) == 1
    assert inserted_suggestions[0]["subject"] == "Field Trip Permission Slip"
    assert inserted_suggestions[0]["triage_category"] == "school"
    assert inserted_suggestions[0]["visibility"] == "household"


def test_gmail_suggestion_routes_delegate_with_user_circles():
    from app.routers.connectors import (
        api_dismiss_all_google_suggestions,
        api_dismiss_google_suggestion,
        api_list_google_suggestions,
        api_save_google_suggestion,
    )

    user = UserContext(username="Anusha", circles=["household", "parents"])
    with patch("app.routers.connectors.list_pending_gmail_suggestions", return_value=[{"id": "s1"}]) as mock_list:
        assert api_list_google_suggestions(limit=10, user=user) == [{"id": "s1"}]
        mock_list.assert_called_once_with("Anusha", user_circles=["household", "parents"], limit=10)

    with patch("app.routers.connectors.approve_gmail_suggestion", return_value={"ok": True, "document_id": "d1"}) as mock_save:
        assert api_save_google_suggestion("s1", user=user) == {"ok": True, "document_id": "d1"}
        mock_save.assert_called_once_with("s1", username="Anusha", user_circles=["household", "parents"])

    with patch("app.routers.connectors.dismiss_all_pending_gmail_suggestions", return_value={"ok": True, "dismissed_count": 3}) as mock_all:
        assert api_dismiss_all_google_suggestions(user=user) == {"ok": True, "dismissed_count": 3}
        mock_all.assert_called_once_with(username="Anusha", user_circles=["household", "parents"])

    with patch("app.routers.connectors.dismiss_gmail_suggestion", side_effect=ValueError("Gmail suggestion not found.")):
        with pytest.raises(HTTPException) as exc:
            api_dismiss_google_suggestion("missing", user=user)
        assert exc.value.status_code == 404


def test_gmail_sync_deduplicates_suggestions_within_same_thread():
    from app.services.gmail_sync import _sync_gmail_for_token_pair

    prof_resp = MagicMock(status_code=200)
    prof_resp.json.return_value = {"historyId": "9200"}
    labels_resp = MagicMock(status_code=200)
    labels_resp.json.return_value = {"labels": []}
    hist_resp = MagicMock(status_code=200)
    hist_resp.json.return_value = {
        "historyId": "9200",
        "history": [
            {"messagesAdded": [{"message": {"id": "m1"}}, {"message": {"id": "m2"}}]},
        ],
    }

    meta_1 = MagicMock(status_code=200)
    meta_1.json.return_value = {
        "id": "m1",
        "threadId": "shared_thr_99",
        "labelIds": ["INBOX"],
        "snippet": "Dentist appointment confirmed",
        "payload": {"headers": [{"name": "From", "value": "office@dental.test"}, {"name": "Subject", "value": "Dentist Confirmation"}]},
    }
    meta_2 = MagicMock(status_code=200)
    meta_2.json.return_value = {
        "id": "m2",
        "threadId": "shared_thr_99",
        "labelIds": ["INBOX"],
        "snippet": "Re: Dentist appointment confirmed",
        "payload": {"headers": [{"name": "From", "value": "office@dental.test"}, {"name": "Subject", "value": "Re: Dentist Confirmation"}]},
    }

    row = {
        "id": "00000000-0000-0000-0000-000000000012",
        "username": "Brett",
        "scope": "personal",
        "account_email": "brett@example.com",
        "config": {"sync_enabled": True, "sync_mode": "label_and_review", "gmail_label": "Krakari"},
        "sync_cursor": {"history_id": "9100"},
    }
    inserted: list[dict] = []

    with (
        patch("app.services.gmail_sync.httpx.get", side_effect=[prof_resp, labels_resp, hist_resp, meta_1, meta_2]),
        patch("app.services.gmail_sync._already_ingested", return_value=False),
        patch("app.services.gmail_sync._already_suggested", return_value=False),
        patch(
            "app.services.gmail_sync._classify_email_relevance",
            return_value={"relevant": True, "category": "medical", "reason": "Dental appointment"},
        ),
        patch("app.services.gmail_sync._insert_suggestion", side_effect=lambda **kw: inserted.append(kw) or True),
        patch("app.services.gmail_sync._save_cursor"),
    ):
        res = _sync_gmail_for_token_pair("tok", row, fallback_username="Brett", force=True)

    assert res["ok"] is True
    assert res["suggested"] == 1
    assert res["skip_reasons"] == {"duplicate_thread": 1}
    assert len(inserted) == 1


def test_gmail_ingest_downloads_and_queues_pdf_attachments_linked_to_parent():
    import base64
    from uuid import UUID
    from app.services.gmail_sync import _ingest_gmail_full_message

    pdf_bytes = b"%PDF-1.4 fake pediatric summary pdf content"
    b64_pdf = base64.urlsafe_b64encode(pdf_bytes).decode("ascii")
    b64_body = base64.urlsafe_b64encode(b"See attached.").decode("ascii")

    full_resp = MagicMock(status_code=200)
    full_resp.json.return_value = {
        "id": "msg_att_1",
        "threadId": "thr_att_1",
        "snippet": "See attached.",
        "payload": {
            "mimeType": "multipart/mixed",
            "headers": [
                {"name": "From", "value": "clinic@pediatrics.test"},
                {"name": "Subject", "value": "Visit Summary"},
                {"name": "Date", "value": "Sun, 27 Dec 2026 10:00:00 -0500"},
            ],
            "parts": [
                {"mimeType": "text/plain", "body": {"data": b64_body}},
                {
                    "mimeType": "application/pdf",
                    "filename": "visit-summary.pdf",
                    "body": {"attachmentId": "ATT_123", "size": 45000},
                },
                {
                    "mimeType": "image/png",
                    "filename": "sig-logo.png",
                    "headers": [{"name": "Content-Disposition", "value": "inline"}],
                    "body": {"attachmentId": "ATT_TINY", "size": 2048},
                },
            ],
        },
    }
    att_resp = MagicMock(status_code=200)
    att_resp.json.return_value = {"data": b64_pdf}

    parent_id = "11111111-2222-3333-4444-555555555555"
    captured_files: list[dict] = []

    def fake_ingest_file(**kw):
        captured_files.append(
            {
                "filename": kw["filename"],
                "content_type": kw["content_type"],
                "parent_document_id": kw["parent_document_id"],
                "external_id": kw["external_id"],
                "bytes": kw["file_path"].read_bytes(),
            }
        )
        kw["file_path"].unlink(missing_ok=True)
        return MagicMock(document_id="22222222-2222-3333-4444-555555555555")

    with (
        patch("app.services.gmail_sync.httpx.get", side_effect=[full_resp, att_resp]),
        patch("app.services.gmail_sync.ingest_note", return_value=MagicMock(document_id=parent_id)) as mock_note,
        patch("app.services.gmail_sync.ingest_file_from_path", side_effect=fake_ingest_file),
        patch("app.services.gmail_sync._emit_domain_event"),
    ):
        ok, doc_id, reason = _ingest_gmail_full_message(
            headers={"Authorization": "Bearer tok"},
            mid="msg_att_1",
            ext_id="gmail:msg_att_1",
            row={"account_email": "brett@example.com"},
            username="Brett",
            visibility="private",
            tags=["gmail-triaged"],
            sync_attachments=True,
        )

    assert ok is True
    assert doc_id == parent_id
    assert reason == ""
    assert mock_note.call_count == 1
    # Only the real PDF was queued (the tiny 2 KB inline signature logo was dropped!)
    assert len(captured_files) == 1
    assert captured_files[0]["filename"] == "visit-summary.pdf"
    assert captured_files[0]["parent_document_id"] == UUID(parent_id)
    assert captured_files[0]["external_id"] == "gmail:msg_att_1:att:0"
    assert captured_files[0]["bytes"] == pdf_bytes
