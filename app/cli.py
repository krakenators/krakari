"""Portable Family Brain CLI (`python -m app.cli backup|restore`).

Creates a self-contained `.tar.gz` archive holding:
- `manifest.json` (format version, timestamp, table row counts, blob count)
- `db/<table>.jsonl` (portable JSONL snapshots of core household tables)
- `blobs/<key>` (uploaded PDFs/photos from local filesystem or S3 storage)
"""

from __future__ import annotations

import argparse
import io
import json
import sys
import tarfile
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

from app.config import get_settings
from app.db import close_pool, get_conn, init_pool
from app.storage import LocalFilesystemStore, get_storage

BACKUP_TABLES: tuple[str, ...] = (
    "household_settings",
    "household_members",
    "entities",
    "documents",
    "events",
    "chat_threads",
    "chat_messages",
    "tasks",
    "lists",
    "list_items",
    "pantry_items",
)


def _json_default(obj: Any) -> Any:
    if isinstance(obj, (datetime, date)):
        return obj.isoformat()
    if isinstance(obj, UUID):
        return str(obj)
    if isinstance(obj, Decimal):
        return float(obj)
    return str(obj)


def _add_bytes_to_tar(tf: tarfile.TarFile, arcname: str, payload: bytes) -> None:
    info = tarfile.TarInfo(name=arcname)
    info.size = len(payload)
    info.mtime = int(datetime.now(timezone.utc).timestamp())
    tf.addfile(info, io.BytesIO(payload))


def create_backup_archive(
    output_path: Path,
    *,
    include_blobs: bool = True,
    blob_dir: Path | None = None,
) -> dict[str, Any]:
    """Export database tables + local blobs into a portable `.tar.gz` archive."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    table_counts: dict[str, int] = {}
    blob_count = 0

    with tarfile.open(output_path, "w:gz") as tf:
        with get_conn() as conn:
            for table in BACKUP_TABLES:
                try:
                    rows = conn.execute(f"SELECT * FROM {table}").fetchall()  # noqa: S608
                except Exception:
                    continue
                lines: list[str] = []
                for row in rows:
                    row_dict = {k: v for k, v in dict(row).items() if k not in ("embedding", "tsv")}
                    lines.append(json.dumps(row_dict, default=_json_default))
                payload = ("\n".join(lines) + ("\n" if lines else "")).encode("utf-8")
                _add_bytes_to_tar(tf, f"db/{table}.jsonl", payload)
                table_counts[table] = len(lines)

        if include_blobs:
            store = LocalFilesystemStore(blob_dir) if blob_dir is not None else get_storage()
            if isinstance(store, LocalFilesystemStore):
                for key in store.list_keys():
                    src = store._safe_path(key)
                    if src.is_file():
                        tf.add(src, arcname=f"blobs/{key}")
                        blob_count += 1

        manifest = {
            "format_version": 1,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "household_name": get_settings().household_name,
            "tables": table_counts,
            "blob_count": blob_count,
        }
        _add_bytes_to_tar(tf, "manifest.json", json.dumps(manifest, indent=2).encode("utf-8"))

    return manifest


def inspect_backup_archive(archive_path: Path) -> dict[str, Any]:
    """Read and validate `manifest.json` from a Family Brain backup archive."""
    with tarfile.open(archive_path, "r:gz") as tf:
        member = tf.getmember("manifest.json")
        fp = tf.extractfile(member)
        if fp is None:
            raise ValueError("Backup archive is missing manifest.json")
        return json.loads(fp.read().decode("utf-8"))


def restore_blobs_from_archive(archive_path: Path, dest_dir: Path | None = None) -> int:
    """Safely extract `blobs/*` from a backup archive into a LocalFilesystemStore directory."""
    store = LocalFilesystemStore(dest_dir)
    restored = 0
    with tarfile.open(archive_path, "r:gz") as tf:
        for member in tf.getmembers():
            if not member.isfile() or not member.name.startswith("blobs/"):
                continue
            rel_key = member.name[len("blobs/") :].lstrip("/")
            if not rel_key:
                continue
            target = store._safe_path(rel_key)
            target.parent.mkdir(parents=True, exist_ok=True)
            fp = tf.extractfile(member)
            if fp is None:
                continue
            target.write_bytes(fp.read())
            restored += 1
    return restored


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli", description="Family Brain operations CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_bak = sub.add_parser("backup", help="Export DB tables and local blobs to a .tar.gz archive")
    p_bak.add_argument("--output", "-o", required=True, help="Output .tar.gz path")
    p_bak.add_argument("--no-blobs", action="store_true", help="Skip blob files")

    p_ins = sub.add_parser("inspect", help="Inspect a backup archive manifest")
    p_ins.add_argument("--input", "-i", required=True, help="Input .tar.gz path")

    p_res = sub.add_parser("restore-blobs", help="Restore local blob files from a backup archive")
    p_res.add_argument("--input", "-i", required=True, help="Input .tar.gz path")
    p_res.add_argument("--dest", default=None, help="Target local blob directory (defaults to LOCAL_STORAGE_DIR)")

    args = parser.parse_args(argv)

    if args.command == "inspect":
        manifest = inspect_backup_archive(Path(args.input))
        print(json.dumps(manifest, indent=2))
        return 0

    if args.command == "restore-blobs":
        count = restore_blobs_from_archive(Path(args.input), Path(args.dest) if args.dest else None)
        print(f"Restored {count} blob file(s).")
        return 0

    if args.command == "backup":
        init_pool()
        try:
            manifest = create_backup_archive(Path(args.output), include_blobs=not args.no_blobs)
            print(json.dumps(manifest, indent=2))
        finally:
            close_pool()
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
