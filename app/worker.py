"""Durable Postgres SKIP LOCKED ingestion worker (`python -m app.worker`).

Claims queued jobs from `ingest_jobs` ordered by priority (interactive UI uploads
first, background connector syncs second), processes each document via
`process_queued_document()`, updates live stage progress on `documents`, and retries
transient errors with exponential backoff.
"""

import json
import logging
import os
import signal
import socket
import time
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from pathlib import Path
from typing import Any

from app.config import get_settings
from app.db import close_pool, get_conn, init_pool
from app.observability import record_worker_job, start_metrics_http_server
from app.registries import job_registry
from app.services.bootstrap import bootstrap_domain_plugins
from app.services.ingest import process_queued_document, update_document_progress
from app.services.kitchen import process_queued_recipe
from app.services.smart_capture import process_smart_capture


def _register_default_jobs() -> None:
    job_registry.register("process_document", lambda doc_id: process_queued_document(doc_id))
    job_registry.register("import_recipe_url", lambda doc_id: process_queued_recipe(doc_id))
    job_registry.register("import_recipe_note", lambda doc_id: process_queued_recipe(doc_id))
    job_registry.register("smart_capture", lambda doc_id: process_smart_capture(doc_id))
    job_registry.set_default(lambda doc_id: process_queued_document(doc_id))


_register_default_jobs()
bootstrap_domain_plugins()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("app.worker")

_SHUTDOWN = False


def _handle_signal(signum: int, _frame: Any) -> None:
    global _SHUTDOWN
    logger.info("Received signal %d; finishing current job before shutdown", signum)
    _SHUTDOWN = True


def _worker_id() -> str:
    return f"{socket.gethostname()}:{os.getpid()}"


def reclaim_stale_jobs(stale_seconds: int) -> int:
    """Re-queue running jobs whose worker crashed or timed out, or dead-letter exhausted jobs."""
    with get_conn() as conn:
        requeued = conn.execute(
            """
            UPDATE ingest_jobs
            SET status = CASE WHEN attempts >= max_attempts THEN 'dead' ELSE 'queued' END,
                locked_by = NULL,
                locked_at = NULL,
                run_after = now(),
                last_error = COALESCE(last_error, 'Worker lock expired; reclaimed')
            WHERE status = 'running'
              AND locked_at < now() - make_interval(secs => %s)
            RETURNING id, document_id, status
            """,
            (stale_seconds,),
        ).fetchall()
        for row in requeued:
            if row["status"] == "dead":
                conn.execute(
                    """
                    UPDATE documents
                    SET status = 'failed',
                        progress_stage = 'failed',
                        progress_detail = '{"message": "Processing timed out after retries"}'::jsonb,
                        error_message = 'Worker lock expired after maximum retries'
                    WHERE id = %s::uuid
                    """,
                    (str(row["document_id"]),),
                )
        conn.commit()
    return len(requeued)


def claim_next_job(worker_name: str) -> dict[str, Any] | None:
    with get_conn() as conn:
        row = conn.execute(
            """
            WITH next_job AS (
                SELECT id
                FROM ingest_jobs
                WHERE status = 'queued'
                  AND run_after <= now()
                ORDER BY priority ASC, run_after ASC, created_at ASC
                LIMIT 1
                FOR UPDATE SKIP LOCKED
            )
            UPDATE ingest_jobs j
            SET status = 'running',
                attempts = j.attempts + 1,
                locked_by = %s,
                locked_at = now(),
                updated_at = now()
            FROM next_job
            WHERE j.id = next_job.id
            RETURNING j.id, j.document_id, j.job_type, j.attempts, j.max_attempts, j.priority
            """,
            (worker_name,),
        ).fetchone()
        conn.commit()
    return dict(row) if row else None


def complete_job(job_id: Any) -> None:
    with get_conn() as conn:
        conn.execute(
            """
            UPDATE ingest_jobs
            SET status = 'completed',
                locked_by = NULL,
                locked_at = NULL,
                last_error = NULL
            WHERE id = %s::uuid
            """,
            (str(job_id),),
        )
        conn.commit()


def fail_job(job: dict[str, Any], exc: Exception) -> None:
    attempts = int(job["attempts"])
    max_attempts = int(job["max_attempts"])
    err_msg = str(exc)[:1000]
    will_retry = attempts < max_attempts
    backoff_seconds = 30 * (2 ** max(0, attempts - 1))

    with get_conn() as conn:
        if will_retry:
            conn.execute(
                """
                UPDATE ingest_jobs
                SET status = 'queued',
                    locked_by = NULL,
                    locked_at = NULL,
                    run_after = now() + make_interval(secs => %s),
                    last_error = %s
                WHERE id = %s::uuid
                """,
                (backoff_seconds, err_msg, str(job["id"])),
            )
            conn.commit()
        else:
            conn.execute(
                """
                UPDATE ingest_jobs
                SET status = 'dead',
                    locked_by = NULL,
                    locked_at = NULL,
                    last_error = %s
                WHERE id = %s::uuid
                """,
                (err_msg, str(job["id"])),
            )
            conn.execute(
                """
                UPDATE documents
                SET status = 'failed',
                    progress_stage = 'failed',
                    progress_detail = %s::jsonb,
                    error_message = %s
                WHERE id = %s::uuid
                """,
                (json.dumps({"message": err_msg[:300]}), err_msg, str(job["document_id"])),
            )
            conn.commit()

    record_worker_job(job.get("job_type") or "process_document", "retrying" if will_retry else "failed")

    # Keep progress update outside the DB transaction above to avoid nested pool checkouts
    if will_retry:
        update_document_progress(
            job["document_id"],
            "retrying",
            {
                "message": f"Retrying after error (attempt {attempts}/{max_attempts})…",
                "attempt": attempts,
                "max_attempts": max_attempts,
            },
            status="queued",
        )


def _execute_claimed_job(job: dict[str, Any]) -> None:
    """Execute a previously claimed ingest job, marking it completed or failed/retrying."""
    logger.info(
        "Claimed job %s for document %s (priority=%s, attempt=%s/%s)",
        job["id"],
        job["document_id"],
        job["priority"],
        job["attempts"],
        job["max_attempts"],
    )
    try:
        job_type = job.get("job_type") or "process_document"
        res = job_registry.dispatch(job_type, job["document_id"])
        complete_job(job["id"])
        record_worker_job(job_type, "completed")
        logger.info(
            "Completed job %s for document %s (%s, %d chunks, %d events)",
            job["id"],
            job["document_id"],
            res.title,
            res.chunks_created,
            res.events_created,
        )
    except Exception as exc:
        logger.exception("Job %s failed for document %s", job["id"], job["document_id"])
        fail_job(job, exc)


def run_once(worker_name: str | None = None) -> bool:
    """Claim and execute a single queued job. Returns True if a job was processed."""
    name = worker_name or _worker_id()
    job = claim_next_job(name)
    if not job:
        return False
    _execute_claimed_job(job)
    return True


def _touch_heartbeat(path_str: str) -> None:
    if not path_str:
        return
    try:
        hb = Path(path_str)
        hb.parent.mkdir(parents=True, exist_ok=True)
        hb.write_text(f"{int(time.time())}\n", encoding="utf-8")
    except OSError:
        pass


def main() -> None:
    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)

    settings = get_settings()
    worker_name = _worker_id()
    poll_interval = max(0.25, settings.worker_poll_interval_seconds)
    stale_seconds = max(60, settings.worker_stale_lock_seconds)
    concurrency = max(1, min(16, int(settings.worker_concurrency)))

    init_pool()
    metrics_server = None
    if settings.worker_metrics_port > 0:
        try:
            metrics_server = start_metrics_http_server(settings.worker_metrics_port)
            logger.info("Worker Prometheus metrics listening on :%d/metrics", settings.worker_metrics_port)
        except OSError:
            logger.warning("Failed to bind worker metrics server on port %d", settings.worker_metrics_port, exc_info=True)
    logger.info(
        "Krakari worker started (id=%s, app_env=%s, concurrency=%d, poll=%.2fs)",
        worker_name,
        settings.app_env,
        concurrency,
        poll_interval,
    )

    last_reclaim = 0.0
    in_flight: set[Future[None]] = set()
    executor = ThreadPoolExecutor(max_workers=concurrency, thread_name_prefix="ingest-worker")
    try:
        while not _SHUTDOWN:
            _touch_heartbeat(settings.worker_heartbeat_path)
            now = time.monotonic()
            if now - last_reclaim >= 60.0:
                try:
                    reclaimed = reclaim_stale_jobs(stale_seconds)
                    if reclaimed:
                        logger.warning("Reclaimed %d stale ingest job(s)", reclaimed)
                except Exception:
                    logger.exception("Error while reclaiming stale jobs")
                try:
                    from app.services.notifications import process_due_notifications

                    notif_summary = process_due_notifications()
                    if notif_summary.get("reminders_sent") or notif_summary.get("digests_sent"):
                        logger.info(
                            "Dispatched scheduled notifications (reminders=%d, digests=%d)",
                            notif_summary["reminders_sent"],
                            notif_summary["digests_sent"],
                        )
                except Exception:
                    logger.exception("Error while processing scheduled notifications")
                try:
                    from app.services.gmail_sync import process_due_connector_syncs

                    sync_summary = process_due_connector_syncs()
                    if sync_summary.get("synced") or sync_summary.get("errors"):
                        logger.info(
                            "Processed scheduled connector syncs (synced=%d, errors=%d)",
                            sync_summary["synced"],
                            sync_summary["errors"],
                        )
                except Exception:
                    logger.exception("Error while processing scheduled connector syncs")
                last_reclaim = now

            # Reap completed worker futures
            done = {f for f in in_flight if f.done()}
            for fut in done:
                in_flight.discard(fut)
                try:
                    fut.result()
                except Exception:
                    logger.exception("Unhandled worker thread exception")

            # Fill all available concurrency slots with queued jobs
            while not _SHUTDOWN and len(in_flight) < concurrency:
                try:
                    job = claim_next_job(worker_name)
                except Exception:
                    logger.exception("Error while claiming next ingest job")
                    job = None
                if not job:
                    break
                in_flight.add(executor.submit(_execute_claimed_job, job))

            if in_flight:
                wait(in_flight, timeout=poll_interval, return_when=FIRST_COMPLETED)
            else:
                time.sleep(poll_interval)
    finally:
        executor.shutdown(wait=True)
        if metrics_server is not None:
            metrics_server.shutdown()
            metrics_server.server_close()
        close_pool()
        logger.info("Krakari worker stopped cleanly")


if __name__ == "__main__":
    main()
