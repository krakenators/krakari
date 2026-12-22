"""Pluggable BlobStore supporting Local Filesystem (`STORAGE_BACKEND=local`) and S3 (`s3`).

- `STORAGE_BACKEND=auto` (default): uses S3 when S3 credentials are configured, otherwise
  falls back to `LocalFilesystemStore` at `LOCAL_STORAGE_DIR` so self-hosters using Docker
  Compose get durable uploads + async background worker processing with zero S3/MinIO setup!
"""

from __future__ import annotations

import logging
import mimetypes
import re
import shutil
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from app.config import get_settings

logger = logging.getLogger(__name__)

_STORAGE_LOCK = threading.Lock()
_STORAGE_SINGLETON: tuple[tuple[Any, ...], "BlobStore"] | None = None


class BlobStore(Protocol):
    enabled: bool
    backend_name: str
    bucket: str

    def upload_bytes(
        self,
        data: bytes,
        filename: str,
        content_hash: str,
        content_type: str = "application/octet-stream",
    ) -> tuple[str, str]: ...

    def upload_file_path(
        self,
        file_path: Path,
        filename: str,
        content_hash: str,
        content_type: str = "application/octet-stream",
    ) -> tuple[str, str]: ...

    def get_object_stream(self, bucket: str, key: str) -> tuple[Any, str | None, int | None]: ...

    def download_to_path(self, bucket: str, key: str, dest_path: Path) -> Path: ...

    def delete_object(self, bucket: str, key: str) -> bool: ...


def _build_blob_key(filename: str, content_hash: str, prefix: str = "") -> str:
    safe_name = re.sub(r"[^a-zA-Z0-9._-]+", "_", filename).strip("_") or "upload.bin"
    date_prefix = datetime.now(timezone.utc).strftime("%Y/%m")
    base_key = f"uploads/{date_prefix}/{content_hash[:12]}_{safe_name}"
    return f"{prefix}/{base_key}" if prefix else base_key


class _LocalFileBody:
    """Streaming adapter matching boto3 StreamingBody (`iter_chunks` + `close`)."""

    def __init__(self, path: Path) -> None:
        self._fp = path.open("rb")

    def iter_chunks(self, chunk_size: int = 65536):
        while True:
            chunk = self._fp.read(chunk_size)
            if not chunk:
                break
            yield chunk

    def close(self) -> None:
        self._fp.close()


class LocalFilesystemStore:
    """Zero-dependency local volume blob store (`bucket='local'`)."""

    backend_name = "local"

    def __init__(self, base_dir: str | Path | None = None) -> None:
        settings = get_settings()
        self.base_dir = Path(base_dir or settings.local_storage_dir).resolve()
        self.bucket = "local"
        self.prefix = settings.s3_prefix.strip("/")
        self.enabled = True

    def _safe_path(self, key: str) -> Path:
        cleaned = key.lstrip("/").replace("\\", "/")
        candidate = (self.base_dir / cleaned).resolve()
        if not candidate.is_relative_to(self.base_dir):
            raise ValueError("Invalid blob storage key (path traversal blocked)")
        return candidate

    def upload_bytes(
        self,
        data: bytes,
        filename: str,
        content_hash: str,
        content_type: str = "application/octet-stream",
    ) -> tuple[str, str]:
        key = _build_blob_key(filename, content_hash, self.prefix)
        dest = self._safe_path(key)
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(dest.suffix + ".tmp")
        tmp.write_bytes(data)
        tmp.replace(dest)
        return self.bucket, key

    def upload_file_path(
        self,
        file_path: Path,
        filename: str,
        content_hash: str,
        content_type: str = "application/octet-stream",
    ) -> tuple[str, str]:
        key = _build_blob_key(filename, content_hash, self.prefix)
        dest = self._safe_path(key)
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(dest.suffix + ".tmp")
        shutil.copyfile(file_path, tmp)
        tmp.replace(dest)
        return self.bucket, key

    def get_object_stream(self, bucket: str, key: str) -> tuple[Any, str | None, int | None]:
        path = self._safe_path(key)
        if not path.is_file():
            raise FileNotFoundError(f"Local blob not found: {key}")
        guessed = mimetypes.guess_type(path.name)[0]
        return _LocalFileBody(path), guessed, path.stat().st_size

    def download_to_path(self, bucket: str, key: str, dest_path: Path) -> Path:
        src = self._safe_path(key)
        if not src.is_file():
            raise FileNotFoundError(f"Local blob not found: {key}")
        shutil.copyfile(src, dest_path)
        return dest_path

    def delete_object(self, bucket: str, key: str) -> bool:
        try:
            path = self._safe_path(key)
            if path.is_file():
                path.unlink()
                return True
            return False
        except Exception:
            logger.exception("Failed to delete local blob %s", key)
            return False

    def list_keys(self) -> list[str]:
        if not self.base_dir.exists():
            return []
        return sorted(
            p.relative_to(self.base_dir).as_posix()
            for p in self.base_dir.rglob("*")
            if p.is_file() and not p.name.endswith(".tmp")
        )


class S3Storage:
    """S3-compatible object store (Garage, MinIO, Cloudflare R2, AWS S3)."""

    backend_name = "s3"

    def __init__(self) -> None:
        settings = get_settings()
        self.bucket = settings.s3_bucket
        self.prefix = settings.s3_prefix.strip("/")
        self.enabled = bool(settings.s3_access_key_id and settings.s3_secret_access_key)
        addressing_style = settings.s3_addressing_style.strip().lower()
        if addressing_style not in ("path", "virtual", "auto"):
            addressing_style = "path"
        self._client = (
            boto3.client(
                "s3",
                endpoint_url=settings.s3_endpoint_url or None,
                region_name=settings.s3_region,
                aws_access_key_id=settings.s3_access_key_id,
                aws_secret_access_key=settings.s3_secret_access_key,
                config=Config(
                    s3={"addressing_style": addressing_style},
                    connect_timeout=10,
                    read_timeout=60,
                    retries={"max_attempts": 3, "mode": "standard"},
                ),
            )
            if self.enabled
            else None
        )

    def upload_bytes(
        self,
        data: bytes,
        filename: str,
        content_hash: str,
        content_type: str = "application/octet-stream",
    ) -> tuple[str, str]:
        if not self._client:
            raise RuntimeError("S3 storage credentials are not configured")
        key = _build_blob_key(filename, content_hash, self.prefix)
        self._client.put_object(
            Bucket=self.bucket,
            Key=key,
            Body=data,
            ContentType=content_type,
        )
        return self.bucket, key

    def upload_file_path(
        self,
        file_path: Path,
        filename: str,
        content_hash: str,
        content_type: str = "application/octet-stream",
    ) -> tuple[str, str]:
        """Stream a file from disk to S3 (multipart for large files, minimal RAM)."""
        if not self._client:
            raise RuntimeError("S3 storage credentials are not configured")
        key = _build_blob_key(filename, content_hash, self.prefix)
        self._client.upload_file(
            str(file_path),
            self.bucket,
            key,
            ExtraArgs={"ContentType": content_type},
        )
        return self.bucket, key

    def presigned_url(self, bucket: str, key: str, expires_in: int = 3600) -> str | None:
        if not self._client:
            return None
        return self._client.generate_presigned_url(
            "get_object",
            Params={"Bucket": bucket, "Key": key},
            ExpiresIn=expires_in,
        )

    def get_object_stream(self, bucket: str, key: str) -> tuple[Any, str | None, int | None]:
        if not self._client:
            raise RuntimeError("S3 storage credentials are not configured")
        resp = self._client.get_object(Bucket=bucket, Key=key)
        return resp["Body"], resp.get("ContentType"), resp.get("ContentLength")

    def download_to_path(self, bucket: str, key: str, dest_path: Path) -> Path:
        """Stream an object from S3 directly to a local file path (low RAM)."""
        if not self._client:
            raise RuntimeError("S3 storage credentials are not configured")
        self._client.download_file(bucket, key, str(dest_path))
        return dest_path

    def delete_object(self, bucket: str, key: str) -> bool:
        if not self._client:
            return False
        try:
            self._client.delete_object(Bucket=bucket, Key=key)
            return True
        except ClientError:
            logger.exception("Failed to delete object s3://%s/%s", bucket, key)
            return False


def get_storage() -> BlobStore:
    """Return a cached thread-safe BlobStore singleton (`local` or `s3`)."""
    global _STORAGE_SINGLETON
    settings = get_settings()
    backend = (settings.storage_backend or "auto").strip().lower()
    has_s3 = bool(settings.s3_access_key_id and settings.s3_secret_access_key)
    resolved = "s3" if (backend == "s3" or (backend == "auto" and has_s3)) else "local"

    key = (
        resolved,
        settings.local_storage_dir,
        settings.s3_endpoint_url,
        settings.s3_region,
        settings.s3_bucket,
        settings.s3_prefix,
        settings.s3_access_key_id,
        settings.s3_addressing_style,
    )
    with _STORAGE_LOCK:
        if _STORAGE_SINGLETON is None or _STORAGE_SINGLETON[0] != key:
            store: BlobStore = S3Storage() if resolved == "s3" else LocalFilesystemStore()
            _STORAGE_SINGLETON = (key, store)
        return _STORAGE_SINGLETON[1]


def get_storage_for_bucket(bucket: str | None) -> BlobStore:
    """Resolve the right BlobStore for an existing document row (`bucket='local'` vs S3)."""
    if bucket == "local":
        return LocalFilesystemStore()
    return get_storage()
