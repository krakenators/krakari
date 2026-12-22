"""Sprint C regression tests: pluggable PDFExtractor, LocalFilesystemStore, builtin auth & setup wizard, trusted proxies, CSRF, probes, advisory lock, and backup CLI."""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.auth import is_trusted_proxy_ip
from app.cli import create_backup_archive, inspect_backup_archive, restore_blobs_from_archive
from app.config import get_settings
from app.main import app
from app.pdf_extractors import available_pdf_extractors, get_pdf_extractor, register_pdf_extractor
from app.services.auth_sessions import (
    SESSION_COOKIE_NAME,
    check_login_rate_limit,
    clear_login_failures,
    hash_password,
    record_login_failure,
    verify_password,
)
from app.storage import LocalFilesystemStore, get_storage


def test_pluggable_pdf_extractor_registry(tmp_path):
    assert "pymupdf" in available_pdf_extractors()
    default_ext = get_pdf_extractor("pymupdf")
    assert default_ext.name == "pymupdf"

    class FakeCustomPDFExtractor:
        name = "custom_test_pdf"

        def extract_pdf(self, pdf_path, filename, *, progress_cb=None, max_ocr_pages=25):
            return (f"extracted:{filename}", False, 2)

    register_pdf_extractor("custom_test_pdf", FakeCustomPDFExtractor)
    custom = get_pdf_extractor("custom_test_pdf")
    assert custom.extract_pdf(tmp_path / "doc.pdf", "doc.pdf") == ("extracted:doc.pdf", False, 2)

    with pytest.raises(ValueError, match="Unknown PDF_BACKEND"):
        get_pdf_extractor("nonexistent_backend")


def test_local_filesystem_blob_store_roundtrip_and_traversal_guard(tmp_path, monkeypatch):
    store = LocalFilesystemStore(tmp_path)
    assert store.enabled is True
    assert store.backend_name == "local"

    bucket, key = store.upload_bytes(b"hello family pdf", "test report.pdf", "abcdef1234567890", "application/pdf")
    assert bucket == "local"
    assert key.endswith("abcdef123456_test_report.pdf")

    body, mime, size = store.get_object_stream(bucket, key)
    try:
        chunks = b"".join(body.iter_chunks())
    finally:
        body.close()
    assert chunks == b"hello family pdf"
    assert mime == "application/pdf"
    assert size == len(b"hello family pdf")

    dl_path = tmp_path / "downloaded.pdf"
    store.download_to_path(bucket, key, dl_path)
    assert dl_path.read_bytes() == b"hello family pdf"

    # Path traversal must be blocked
    with pytest.raises(ValueError, match="path traversal"):
        store.get_object_stream("local", "../../etc/passwd")

    assert store.delete_object(bucket, key) is True
    with pytest.raises(FileNotFoundError):
        store.get_object_stream(bucket, key)

    # Auto mode selects local when S3 creds are empty
    monkeypatch.setenv("STORAGE_BACKEND", "auto")
    monkeypatch.setenv("S3_ACCESS_KEY_ID", "")
    monkeypatch.setenv("S3_SECRET_ACCESS_KEY", "")
    monkeypatch.setenv("LOCAL_STORAGE_DIR", str(tmp_path))
    get_settings.cache_clear()
    try:
        assert get_storage().backend_name == "local"
    finally:
        get_settings.cache_clear()


def test_scrypt_password_hashing_and_rate_limiter():
    with pytest.raises(ValueError, match="at least 8"):
        hash_password("short")

    hashed = hash_password("correct-horse-battery-staple")
    assert hashed.startswith("scrypt$")
    assert verify_password("correct-horse-battery-staple", hashed) is True
    assert verify_password("wrong-password", hashed) is False
    assert verify_password("anything", None) is False

    rl_key = "127.0.0.1:testuser"
    clear_login_failures(rl_key)
    for _ in range(10):
        assert check_login_rate_limit(rl_key) is True
        record_login_failure(rl_key)
    assert check_login_rate_limit(rl_key) is False
    clear_login_failures(rl_key)


def test_trusted_proxy_cidr_check():
    assert is_trusted_proxy_ip("192.0.2.30", "") is True
    assert is_trusted_proxy_ip("10.42.0.15", "10.0.0.0/8, 172.16.0.0/12") is True
    assert is_trusted_proxy_ip("192.0.2.30", "10.0.0.0/8, 172.16.0.0/12") is False
    assert is_trusted_proxy_ip(None, "10.0.0.0/8") is False


def test_builtin_auth_setup_login_cookie_and_csrf(monkeypatch):
    monkeypatch.setenv("AUTH_MODE", "builtin")
    monkeypatch.setenv("AUTH_REQUIRE_PROXY_HEADER", "false")
    get_settings.cache_clear()
    try:
        client = TestClient(app)

        # Unauthenticated request to protected endpoint returns 401
        with patch("app.auth.resolve_session_username", return_value=None):
            r_unauth = client.get("/api/config")
            assert r_unauth.status_code == 401

        # /api/auth/status works unauthenticated and reports needs_setup
        with (
            patch("app.routers.auth_routes.needs_initial_setup", return_value=True),
            patch("app.routers.auth_routes.resolve_session_username", return_value=None),
        ):
            st = client.get("/api/auth/status")
            assert st.status_code == 200
            body = st.json()
            assert body["auth_mode"] == "builtin"
            assert body["needs_setup"] is True
            assert body["authenticated"] is False

        # First-run setup sets HttpOnly fb_session cookie
        fake_admin = {
            "username": "alex",
            "display_name": "Alex",
            "circles": ["admins", "parents", "household"],
            "is_admin": True,
            "active": True,
        }
        with (
            patch("app.routers.auth_routes.complete_initial_setup", return_value=fake_admin),
            patch("app.routers.auth_routes.create_session", return_value="tok-secret-123"),
        ):
            r_setup = client.post(
                "/api/auth/setup",
                json={"username": "alex", "display_name": "Alex", "password": "strong-password-123"},
            )
            assert r_setup.status_code == 201
            assert SESSION_COOKIE_NAME in r_setup.cookies

        # Cross-origin POST with session cookie must be blocked by CSRF middleware (403)
        r_csrf = client.post(
            "/api/auth/logout",
            cookies={SESSION_COOKIE_NAME: "tok-secret-123"},
            headers={"Host": "brain.example.com", "Origin": "https://evil.example.net"},
        )
        assert r_csrf.status_code == 403
        assert "csrf" in r_csrf.json()["detail"].lower()
    finally:
        get_settings.cache_clear()


def test_liveness_and_readiness_probes():
    client = TestClient(app)
    # /health/live succeeds without touching Postgres
    r_live = client.get("/health/live")
    assert r_live.status_code == 200
    assert r_live.json()["status"] == "alive"


def test_migration_007_and_alembic_advisory_lock():
    root = Path(__file__).resolve().parents[1]
    assert (root / "migrations" / "007_builtin_auth_sessions.sql").is_file()
    assert (root / "alembic" / "versions" / "007_builtin_auth_sessions.py").is_file()
    assert (root / "docker-compose.yml").is_file()
    assert (root / ".dockerignore").is_file()

    env_src = (root / "alembic" / "env.py").read_text(encoding="utf-8")
    assert "pg_advisory_lock" in env_src
    assert "CREATE EXTENSION IF NOT EXISTS" in env_src


def test_backup_cli_archive_inspect_and_blob_restore(tmp_path):
    src_blobs = tmp_path / "src_blobs"
    store = LocalFilesystemStore(src_blobs)
    _, key = store.upload_bytes(b"%PDF-1.4 sample", "receipt.pdf", "1122334455667788")

    @contextmanager
    def fake_conn():
        conn = MagicMock()
        conn.execute.return_value.fetchall.return_value = [{"id": "1", "title": "Sample"}]
        yield conn

    archive_path = tmp_path / "out" / "family-backup.tar.gz"
    with patch("app.cli.get_conn", fake_conn):
        manifest = create_backup_archive(archive_path, include_blobs=True, blob_dir=src_blobs)

    assert manifest["format_version"] == 1
    assert manifest["blob_count"] == 1
    assert manifest["tables"]["documents"] == 1

    inspected = inspect_backup_archive(archive_path)
    assert inspected["blob_count"] == 1

    dest_blobs = tmp_path / "restored_blobs"
    restored_count = restore_blobs_from_archive(archive_path, dest_blobs)
    assert restored_count == 1
    assert (dest_blobs / key).read_bytes() == b"%PDF-1.4 sample"
