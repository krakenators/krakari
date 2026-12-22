"""Sprint A regression tests for security hardening, auth boundaries, SSRF, XSS, and live bug fixes."""

from __future__ import annotations

import io
import ipaddress
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from app.auth import get_user_context
from app.config import get_settings
from app.main import app
from app.mcp_client import _expand_env_vars
from app.schemas import NoteIngestRequest, PaperlessWebhookRequest
from app.services.household import MemberDeactivatedError, validate_target_circle
from app.services.kitchen import (
    _fetch_public_html_safely,
    _is_global_public_ip,
    adapt_recipe,
)
from app.services.mcp_actions import approve_pending_action


def test_local_mode_does_not_trust_spoofed_remote_groups(monkeypatch):
    monkeypatch.setenv("AUTH_REQUIRE_PROXY_HEADER", "false")
    get_settings.cache_clear()
    try:
        ctx = get_user_context(
            remote_user="sam",
            remote_groups="admins,parents",
            x_family_user="Sam",
        )
        assert ctx.auth_mode == "local"
        assert ctx.is_admin is False
        assert "admins" not in ctx.circles
    finally:
        get_settings.cache_clear()


def test_deactivated_member_raises_403(monkeypatch):
    monkeypatch.setenv("AUTH_REQUIRE_PROXY_HEADER", "true")
    get_settings.cache_clear()
    try:
        with patch(
            "app.auth.resolve_user_circles",
            side_effect=MemberDeactivatedError("Household member 'bob' is deactivated."),
        ):
            client = TestClient(app)
            resp = client.get("/api/config", headers={"Remote-User": "bob"})
            assert resp.status_code == 403
            assert "deactivated" in resp.json()["detail"].lower()
    finally:
        get_settings.cache_clear()


def test_unauthenticated_endpoints_require_auth_in_proxy_mode(monkeypatch):
    monkeypatch.setenv("AUTH_REQUIRE_PROXY_HEADER", "true")
    get_settings.cache_clear()
    try:
        client = TestClient(app)
        uid = str(uuid4())
        for method, path, body in [
            ("GET", "/people", None),
            ("POST", "/people", {"canonical_name": "Mallory"}),
            ("PATCH", f"/events/{uid}", {"title": "Tampered"}),
            ("DELETE", f"/events/{uid}", None),
            ("POST", f"/api/documents/{uid}/derive-entities", None),
            ("GET", "/api/entities", None),
            ("POST", "/api/entities", {"entity_type": "person", "canonical_name": "Mallory"}),
            ("GET", f"/api/entities/{uid}", None),
            ("PATCH", f"/api/entities/{uid}", {"canonical_name": "Mallory"}),
            ("DELETE", f"/api/entities/{uid}", None),
            ("POST", f"/api/entities/{uid}/merge", {"target_id": str(uuid4())}),
        ]:
            resp = client.request(method, path, json=body)
            assert resp.status_code == 401, f"{method} {path} returned {resp.status_code}"
    finally:
        get_settings.cache_clear()


def test_paperless_webhook_fails_closed_when_secret_unset(monkeypatch):
    monkeypatch.setenv("PAPERLESS_WEBHOOK_SECRET", "")
    get_settings.cache_clear()
    try:
        client = TestClient(app)
        resp = client.post(
            "/api/webhooks/paperless",
            json={"paperless_id": 42, "title": "Test", "content": "Hello"},
        )
        assert resp.status_code == 503
    finally:
        get_settings.cache_clear()


def test_schema_url_and_paperless_id_validation():
    with pytest.raises(ValueError):
        NoteIngestRequest(text="hello", external_url="javascript:alert(1)")
    with pytest.raises(ValueError):
        PaperlessWebhookRequest(paperless_id="../admin", content="x")
    with pytest.raises(ValueError):
        PaperlessWebhookRequest(paperless_id=10, paperless_url="data:text/html,<script>1</script>")

    ok = PaperlessWebhookRequest(paperless_id=10, paperless_url="https://paperless.example.com/doc/10")
    assert ok.paperless_id == 10


def test_validate_target_circle_blocks_unauthorized_circles():
    assert validate_target_circle("household", ["household"]) == "household"
    assert validate_target_circle("private", ["household"]) == "private"
    assert validate_target_circle("parents", ["household", "parents"]) == "parents"
    assert validate_target_circle("finance_team", ["household"], is_admin=True) == "finance_team"

    with pytest.raises(PermissionError):
        validate_target_circle("parents", ["household"], is_admin=False)


def test_file_preview_forces_attachment_and_sandbox_for_html_and_svg(monkeypatch):
    monkeypatch.setenv("AUTH_REQUIRE_PROXY_HEADER", "false")
    get_settings.cache_clear()

    fake_row = {
        "id": uuid4(),
        "title": "Evil HTML",
        "s3_bucket": "family-brain",
        "s3_key": "uploads/evil.html",
        "mime_type": "text/html",
        "metadata": {"original_filename": "evil.html"},
    }

    class FakeBody:
        def iter_chunks(self, chunk_size: int = 65536):
            yield b"<script>alert(1)</script>"

        def close(self):
            pass

    @contextmanager
    def fake_conn():
        conn = MagicMock()
        conn.execute.return_value.fetchone.return_value = fake_row
        yield conn

    fake_storage = MagicMock()
    fake_storage.enabled = True
    fake_storage.get_object_stream.return_value = (FakeBody(), "text/html", 25)

    try:
        with (
            patch("app.routers.documents.get_conn", fake_conn),
            patch("app.routers.documents.get_storage", return_value=fake_storage),
        ):
            client = TestClient(app)
            resp = client.get(f"/api/documents/{fake_row['id']}/file")
            assert resp.status_code == 200
            assert resp.headers["content-disposition"].startswith("attachment;")
            assert resp.headers["x-content-type-options"] == "nosniff"
            assert "sandbox" in resp.headers["content-security-policy"]
            assert resp.headers["content-type"].startswith("application/octet-stream")
    finally:
        get_settings.cache_clear()


def test_upload_enforces_max_upload_bytes(monkeypatch):
    monkeypatch.setenv("AUTH_REQUIRE_PROXY_HEADER", "false")
    monkeypatch.setenv("MAX_UPLOAD_BYTES", "16")
    get_settings.cache_clear()
    try:
        client = TestClient(app)
        resp = client.post(
            "/api/ingest/file",
            files={"file": ("big.txt", io.BytesIO(b"x" * 64), "text/plain")},
        )
        assert resp.status_code == 413
    finally:
        get_settings.cache_clear()


def test_ssrf_blocks_cgnat_ipv6_mapped_and_redirect_to_private():
    assert _is_global_public_ip(ipaddress.ip_address("100.64.0.1")) is False  # Tailscale / CGNAT
    assert _is_global_public_ip(ipaddress.ip_address("::ffff:127.0.0.1")) is False
    assert _is_global_public_ip(ipaddress.ip_address("192.0.2.20")) is False
    assert _is_global_public_ip(ipaddress.ip_address("93.184.216.34")) is True

    # Redirect from public host -> private LAN IP must be blocked before following
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "recipes.example.com":
            return httpx.Response(302, headers={"Location": "http://192.0.2.20:3900/secret"})
        return httpx.Response(200, text="should never be reached")

    transport = httpx.MockTransport(handler)
    real_client = httpx.Client(transport=transport, follow_redirects=False)

    with (
        patch("app.services.kitchen_recipes.socket.getaddrinfo") as mock_dns,
        patch("app.services.kitchen_recipes.httpx.Client", return_value=real_client),
    ):
        mock_dns.side_effect = lambda host, *a, **kw: (
            [(None, None, None, None, ("93.184.216.34", 0))]
            if host == "recipes.example.com"
            else [(None, None, None, None, ("192.0.2.20", 0))]
        )
        with pytest.raises(ValueError, match="non-public network address"):
            _fetch_public_html_safely(
                "https://recipes.example.com/start",
                headers={"User-Agent": "FamilyBrainTest/1.0"},
            )


def test_mcp_env_expansion_restricted_to_mcp_prefix(monkeypatch):
    monkeypatch.setenv("MCP_GOOGLE_TOKEN", "allowed-token")
    monkeypatch.setenv("LLM_API_KEY", "super-secret-llm-key")
    assert _expand_env_vars("Bearer ${MCP_GOOGLE_TOKEN}") == "Bearer allowed-token"
    # Non-MCP env vars must NEVER be expanded
    assert _expand_env_vars("${LLM_API_KEY}") == ""


def test_adapt_recipe_uses_embed_documents_and_sets_embedding_model():
    doc_id = uuid4()
    fake_doc = {
        "id": doc_id,
        "title": "Sourdough Bread",
        "domain": "kitchen",
        "raw_text": "# Sourdough Bread\n\n## Ingredients\n- 500g bread flour\n",
        "metadata": {
            "recipe": {
                "title": "Sourdough Bread",
                "ingredients": ["500g bread flour"],
                "instructions": ["Mix and bake."],
            }
        },
        "tags": ["recipe"],
    }

    executed_sql: list[tuple[str, tuple]] = []

    class FakeConn:
        def execute(self, sql, params=None):
            executed_sql.append((str(sql), params or ()))
            return MagicMock()

        def commit(self):
            pass

    @contextmanager
    def fake_get_conn():
        yield FakeConn()

    class FakeEmbedder:
        model = "nomic-embed-text"

        def embed_documents(self, texts):
            return [[0.1] * 4 for _ in texts]

    class FakeLLM:
        enabled = False

    with (
        patch("app.services.kitchen_recipes.get_document_by_id", return_value=fake_doc),
        patch("app.services.kitchen_recipes.LLMClient", return_value=FakeLLM()),
        patch("app.services.kitchen_recipes.EmbeddingClient", return_value=FakeEmbedder()),
        patch("app.services.kitchen_recipes.get_conn", fake_get_conn),
    ):
        updated = adapt_recipe(doc_id, note="Add extra pinch of salt", current_user="Alex")

    assert updated is not None
    insert_chunks = [sql for sql, _ in executed_sql if "INSERT INTO chunks" in sql]
    assert len(insert_chunks) >= 1
    assert "embedding_model" in insert_chunks[0]


def test_approve_pending_action_uses_atomic_claim_and_prevents_double_run():
    action_id = uuid4()
    # Simulate second concurrent click: atomic claim returns None, fallback SELECT sees pending + decided_at set
    class FakeConn:
        def __init__(self):
            self.calls = 0

        def execute(self, sql, params=None):
            self.calls += 1
            res = MagicMock()
            if "UPDATE mcp_pending_actions" in str(sql):
                res.fetchone.return_value = None
            else:
                res.fetchone.return_value = {
                    "id": action_id,
                    "status": "pending",
                    "decided_at": "2026-12-13T12:00:00Z",
                    "expires_at": None,
                }
            return res

        def commit(self):
            pass

    @contextmanager
    def fake_get_conn():
        yield FakeConn()

    with (
        patch("app.services.mcp_actions.get_conn", fake_get_conn),
        patch("app.services.mcp_actions.get_mcp_manager") as mock_mgr,
    ):
        with pytest.raises(ValueError, match="already being executed"):
            approve_pending_action(action_id, owner_user="Alex", user_circles=["household"])
        mock_mgr.return_value.call_tool.assert_not_called()
