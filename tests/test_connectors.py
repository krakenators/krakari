"""Unit tests for Phase 2E/2D: auto-bootstrapped secrets, token vault, OAuth2 PKCE & Google Connector."""

from __future__ import annotations

import base64
import json
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlparse

import pytest

from app.config import get_settings
from app.services.app_settings import (
    clear_settings_cache,
    decrypt_secret,
    encrypt_secret,
    generate_vapid_keypair,
)
from app.services.connectors import (
    build_authorize_url,
    complete_oauth_callback,
    get_valid_access_token,
)
from app.services.google_connector import (
    CONNECTOR_SERVER_NAME,
    call_connector_tool,
    get_connector_tools_for_user,
    get_google_calendar_today,
)


def test_encrypt_decrypt_roundtrip_and_key_mismatch(monkeypatch):
    monkeypatch.setenv("APP_ENCRYPTION_KEY", "test-master-passphrase-alpha")
    get_settings.cache_clear()
    try:
        ct = encrypt_secret('{"access_token":"tok-123","refresh_token":"ref-456"}')
        assert "tok-123" not in ct
        assert decrypt_secret(ct) == '{"access_token":"tok-123","refresh_token":"ref-456"}'

        monkeypatch.setenv("APP_ENCRYPTION_KEY", "different-master-passphrase-beta")
        get_settings.cache_clear()
        with pytest.raises(ValueError, match="Unable to decrypt"):
            decrypt_secret(ct)
    finally:
        get_settings.cache_clear()


def test_generate_vapid_keypair_valid_for_webpush():
    pub_b64, priv_pem = generate_vapid_keypair()
    padded = pub_b64 + "=" * (-len(pub_b64) % 4)
    raw_pub = base64.urlsafe_b64decode(padded)
    # Uncompressed P-256 point: 0x04 || X(32) || Y(32) = 65 bytes
    assert len(raw_pub) == 65
    assert raw_pub[0] == 0x04
    assert "BEGIN PRIVATE KEY" in priv_pem

    # Verify the generated PEM loads as a valid SECP256R1 private key matching pub_b64
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    loaded_priv = serialization.load_pem_private_key(priv_pem.encode("ascii"), password=None)
    assert isinstance(loaded_priv, ec.EllipticCurvePrivateKey)
    derived_pub = loaded_priv.public_key().public_bytes(
        encoding=serialization.Encoding.X962,
        format=serialization.PublicFormat.UncompressedPoint,
    )
    assert derived_pub == raw_pub


def test_google_oauth_authorize_url_and_callback_csrf_protection(monkeypatch):
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://brain.example.com")
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_ID", "client-id-123.apps.googleusercontent.com")
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_SECRET", "client-secret-xyz")
    monkeypatch.setenv("NOTIFICATION_ACTION_SECRET", "unit-test-hmac-secret")
    monkeypatch.setenv("APP_ENCRYPTION_KEY", "unit-test-vault-key")
    get_settings.cache_clear()
    clear_settings_cache()

    try:
        url = build_authorize_url(username="Alex", provider="google")
        parsed = urlparse(url)
        qs = parse_qs(parsed.query)
        assert parsed.netloc == "accounts.google.com"
        assert qs["client_id"] == ["client-id-123.apps.googleusercontent.com"]
        assert qs["redirect_uri"] == ["https://brain.example.com/api/connectors/google/callback"]
        assert qs["code_challenge_method"] == ["S256"]
        assert qs["access_type"] == ["offline"]
        state = qs["state"][0]

        # Cross-user CSRF attempt must be rejected
        with pytest.raises(ValueError, match="user mismatch"):
            complete_oauth_callback(username="Sam", provider="google", code="auth-code", state=state)

        # Valid callback exchanges code + PKCE verifier and stores encrypted tokens
        stored: list[tuple] = []

        @contextmanager
        def fake_conn():
            conn = MagicMock()
            conn.execute.side_effect = lambda sql, params=None: stored.append((sql, params))
            yield conn

        token_resp = MagicMock(status_code=200)
        token_resp.json.return_value = {
            "access_token": "ya29.fresh-access",
            "refresh_token": "1//fresh-refresh",
            "expires_in": 3600,
            "scope": "openid email https://www.googleapis.com/auth/calendar.events",
            "token_type": "Bearer",
        }
        info_resp = MagicMock(status_code=200)
        info_resp.json.return_value = {"email": "alex@example.com", "name": "Alex"}

        with (
            patch("app.services.connectors.httpx.post", return_value=token_resp) as mock_post,
            patch("app.services.connectors.httpx.get", return_value=info_resp),
            patch("app.services.connectors.get_conn", fake_conn),
        ):
            res = complete_oauth_callback(username="Alex", provider="google", code="auth-code", state=state)
            assert res["status"] == "connected"
            assert res["account_email"] == "alex@example.com"
            assert mock_post.call_args.kwargs["data"]["code_verifier"]
            assert mock_post.call_args.kwargs["follow_redirects"] is False
            # Verify stored tokens are encrypted (not plaintext)
            insert_params = stored[0][1]
            encrypted_blob = insert_params[5]
            assert "ya29.fresh-access" not in encrypted_blob
            decrypted = json.loads(decrypt_secret(encrypted_blob))
            assert decrypted["access_token"] == "ya29.fresh-access"
            assert decrypted["refresh_token"] == "1//fresh-refresh"
    finally:
        get_settings.cache_clear()
        clear_settings_cache()


def test_get_valid_access_token_refreshes_expired_token(monkeypatch):
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_ID", "cid")
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_SECRET", "csec")
    monkeypatch.setenv("APP_ENCRYPTION_KEY", "unit-test-vault-key")
    get_settings.cache_clear()
    try:
        old_row = {
            "id": "00000000-0000-0000-0000-000000000001",
            "username": "Alex",
            "provider": "google",
            "status": "connected",
            "account_email": "alex@example.com",
            "encrypted_tokens": encrypt_secret(
                json.dumps({"access_token": "old-tok", "refresh_token": "ref-tok"})
            ),
            "expires_at": datetime.now(timezone.utc) - timedelta(minutes=5),
        }
        refresh_resp = MagicMock(status_code=200)
        refresh_resp.json.return_value = {"access_token": "new-tok", "expires_in": 3600}

        @contextmanager
        def fake_conn():
            yield MagicMock()

        with (
            patch("app.services.connectors._load_connector_row", return_value=old_row),
            patch("app.services.connectors.httpx.post", return_value=refresh_resp),
            patch("app.services.connectors.get_conn", fake_conn),
        ):
            result = get_valid_access_token("Alex", "google")
            assert result is not None
            assert result[0] == "new-tok"
    finally:
        get_settings.cache_clear()


def test_google_connector_tools_and_calendar_briefing():
    fake_pair = ("ya29.tok", {"account_email": "alex@example.com"})
    with patch("app.services.google_connector.get_valid_access_token", return_value=fake_pair):
        tools, tool_map, prompt = get_connector_tools_for_user("Alex")
        assert len(tools) == 5
        assert "alex@example.com" in prompt
        assert tool_map["connector__google__list_calendar_events"].requires_confirmation is False
        assert tool_map["connector__google__search_gmail"].requires_confirmation is False
        assert tool_map["connector__google__create_calendar_event"].requires_confirmation is True
        assert tool_map["connector__google__create_gmail_draft"].requires_confirmation is True

        cal_resp = MagicMock(status_code=200)
        cal_resp.json.return_value = {
            "items": [
                {
                    "id": "ev1",
                    "summary": "Buddy Dental Cleaning",
                    "start": {"dateTime": "2026-12-16T10:00:00-05:00"},
                    "end": {"dateTime": "2026-12-16T11:00:00-05:00"},
                    "location": "Paws & Claws Vet",
                }
            ]
        }
        with patch("app.services.google_connector.httpx.get", return_value=cal_resp):
            briefing_events = get_google_calendar_today("Alex")
            assert len(briefing_events) == 1
            assert briefing_events[0]["title"] == "Buddy Dental Cleaning"
            assert briefing_events[0]["source"] == "alex@example.com"

            tool_res = call_connector_tool(
                server_name=CONNECTOR_SERVER_NAME,
                tool_name="list_calendar_events",
                arguments={"days_ahead": 7},
                current_user="Alex",
            )
            assert tool_res["ok"] is True
            assert tool_res["count"] == 1
