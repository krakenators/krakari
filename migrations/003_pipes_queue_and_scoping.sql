-- =============================================================================
-- 003_pipes_queue_and_scoping.sql
-- Phase 1 — Extensible Pipe Foundation:
--   1. External source identity, parent/child & superseding links, visibility &
--      owner scoping, and live progress tracking on `documents`.
--   2. Durable Postgres SKIP LOCKED `ingest_jobs` queue for dedicated workers.
--   3. Incremental `sync_cursors` state for stateless external connectors.
-- =============================================================================

-- 1. Allow 'queued' status alongside existing document statuses
ALTER TABLE documents DROP CONSTRAINT IF EXISTS documents_status_check;
ALTER TABLE documents
    ADD CONSTRAINT documents_status_check
    CHECK (status IN ('pending', 'queued', 'processing', 'processed', 'failed'));

-- 2. Source identity, relationships, visibility scoping, and live stage progress
ALTER TABLE documents
    ADD COLUMN IF NOT EXISTS external_source        TEXT,
    ADD COLUMN IF NOT EXISTS external_id            TEXT,
    ADD COLUMN IF NOT EXISTS external_url           TEXT,
    ADD COLUMN IF NOT EXISTS parent_document_id     UUID REFERENCES documents(id) ON DELETE SET NULL,
    ADD COLUMN IF NOT EXISTS supersedes_document_id UUID REFERENCES documents(id) ON DELETE SET NULL,
    ADD COLUMN IF NOT EXISTS visibility             TEXT NOT NULL DEFAULT 'household'
        CHECK (visibility IN ('household', 'private')),
    ADD COLUMN IF NOT EXISTS owner_user             TEXT,
    ADD COLUMN IF NOT EXISTS progress_stage         TEXT,
    ADD COLUMN IF NOT EXISTS progress_detail        JSONB NOT NULL DEFAULT '{}'::jsonb;

-- Backfill owner_user from ingested_by for existing records
UPDATE documents
SET owner_user = ingested_by
WHERE owner_user IS NULL
  AND ingested_by IS NOT NULL;

CREATE UNIQUE INDEX IF NOT EXISTS idx_documents_external_unique
    ON documents (external_source, external_id)
    WHERE external_source IS NOT NULL AND external_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_documents_parent
    ON documents (parent_document_id)
    WHERE parent_document_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_documents_visibility_owner
    ON documents (visibility, owner_user);

-- 3. Durable Postgres job queue (SKIP LOCKED)
CREATE TABLE IF NOT EXISTS ingest_jobs (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    document_id     UUID NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    job_type        TEXT NOT NULL DEFAULT 'process_document',
    status          TEXT NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued', 'running', 'completed', 'failed', 'dead')),
    priority        INT NOT NULL DEFAULT 10,
    attempts        INT NOT NULL DEFAULT 0,
    max_attempts    INT NOT NULL DEFAULT 3,
    run_after       TIMESTAMPTZ NOT NULL DEFAULT now(),
    locked_by       TEXT,
    locked_at       TIMESTAMPTZ,
    last_error      TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_ingest_jobs_claimable
    ON ingest_jobs (priority ASC, run_after ASC, created_at ASC)
    WHERE status = 'queued';

CREATE INDEX IF NOT EXISTS idx_ingest_jobs_document
    ON ingest_jobs (document_id);

DROP TRIGGER IF EXISTS trg_ingest_jobs_updated_at ON ingest_jobs;
CREATE TRIGGER trg_ingest_jobs_updated_at
    BEFORE UPDATE ON ingest_jobs
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- 4. Incremental sync cursors for stateless connectors (Gmail, Drive, etc.)
CREATE TABLE IF NOT EXISTS sync_cursors (
    connector_name  TEXT NOT NULL,
    owner_user      TEXT NOT NULL DEFAULT 'household',
    cursor_value    TEXT,
    last_synced_at  TIMESTAMPTZ,
    last_status     TEXT NOT NULL DEFAULT 'idle',
    last_error      TEXT,
    stats           JSONB NOT NULL DEFAULT '{}'::jsonb,
    PRIMARY KEY (connector_name, owner_user)
);
