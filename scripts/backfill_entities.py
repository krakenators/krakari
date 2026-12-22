"""One-shot backfill script to derive Household Directory entities from existing documents.

Calls POST /api/documents/{id}/derive-entities across stored documents (oldest-first so
newer facts enrich older entries cleanly). Safe to re-run (idempotent merge).

Usage:
    python scripts/backfill_entities.py
    python scripts/backfill_entities.py --host brain.example.com   # run against prod
    python scripts/backfill_entities.py --limit 20 --workers 3
"""

from __future__ import annotations

import argparse
import concurrent.futures
import time
from typing import Any

import httpx

DEFAULT_BASE_URL = "http://192.0.2.10"
DEFAULT_HOST_HEADER = "brain-staging.example.com"


def fetch_all_documents(base_url: str, host: str, max_docs: int | None) -> list[dict[str, Any]]:
    headers = {"Host": host}
    docs: list[dict[str, Any]] = []
    offset = 0
    page_size = 100
    with httpx.Client(timeout=30.0) as client:
        while True:
            r = client.get(
                f"{base_url}/api/documents",
                headers=headers,
                params={"limit": page_size, "offset": offset},
            )
            r.raise_for_status()
            batch = r.json()
            if not batch:
                break
            docs.extend(batch)
            if len(batch) < page_size:
                break
            offset += page_size
            if max_docs and len(docs) >= max_docs:
                docs = docs[:max_docs]
                break

    # Process oldest-first so newer notes enrich older standing facts
    docs.reverse()
    return docs


def run_backfill(base_url: str, host: str, workers: int, max_docs: int | None) -> None:
    docs = fetch_all_documents(base_url, host, max_docs)
    print(f"Target: {base_url} (Host: {host}) -> {len(docs)} documents to scan")
    if not docs:
        return

    headers = {"Host": host}
    created_names: list[str] = []
    updated_names: list[str] = []
    errors: list[str] = []

    def _process(doc: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
        doc_id = doc["id"]
        title = doc.get("title") or doc_id[:8]
        with httpx.Client(timeout=90.0) as client:
            r = client.post(
                f"{base_url}/api/documents/{doc_id}/derive-entities",
                headers=headers,
            )
            r.raise_for_status()
            body = r.json()
            return title, body.get("derived_entities", [])

    t0 = time.perf_counter()
    completed = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        futs = [pool.submit(_process, d) for d in docs]
        for fut in concurrent.futures.as_completed(futs):
            completed += 1
            try:
                title, derived = fut.result()
                for ent in derived:
                    label = f"{ent['canonical_name']} ({ent['entity_type']})"
                    if ent.get("action") == "created":
                        created_names.append(label)
                    else:
                        updated_names.append(label)
                if derived or completed % 20 == 0 or completed == len(docs):
                    tag = ", ".join(f"{e['action']}:{e['canonical_name']}" for e in derived) or "no new facts"
                    print(f"  [{completed:3d}/{len(docs)}] {title[:45]:45s} -> {tag}")
            except Exception as exc:
                errors.append(str(exc))
                print(f"  [ERR] {exc}")

    elapsed = time.perf_counter() - t0
    print(f"\nBackfill finished in {elapsed:.1f}s")
    print(f"  Created entities ({len(created_names)}): {', '.join(sorted(set(created_names))) or 'none'}")
    print(f"  Updated entities ({len(updated_names)}): {len(updated_names)} enrichment(s)")
    if errors:
        print(f"  Errors ({len(errors)}): {errors[:5]}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Backfill Household Directory entities from stored documents.")
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL, help="API base URL")
    parser.add_argument("--host", default=DEFAULT_HOST_HEADER, help="HTTP Host header (dev or prod)")
    parser.add_argument("--workers", type=int, default=3, help="Concurrent worker threads (default 3)")
    parser.add_argument("--limit", type=int, default=None, help="Optional max documents to scan")
    args = parser.parse_args()
    run_backfill(args.base_url, args.host, args.workers, args.limit)


if __name__ == "__main__":
    main()
