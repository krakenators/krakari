-- =============================================================================
-- 001_initial_schema.sql
-- PostgreSQL 18 + pgvector (0.8.x) + pg_trgm
-- Note: Extensions `vector` and `pg_trgm` are managed declaratively by CNPG
--       via the `Database` resource in k3s-homelab.
-- =============================================================================

-- Helper trigger for automatic updated_at timestamps
CREATE OR REPLACE FUNCTION set_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = now();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

-- -----------------------------------------------------------------------------
-- 1. PEOPLE: Canonical family roster & aliases
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS people (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    canonical_name  TEXT NOT NULL UNIQUE,
    aliases         TEXT[] NOT NULL DEFAULT '{}',
    relationship    TEXT,
    birth_date      DATE,
    notes           TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_people_aliases_gin
    ON people USING GIN (aliases);

DROP TRIGGER IF EXISTS trg_people_updated_at ON people;
CREATE TRIGGER trg_people_updated_at
    BEFORE UPDATE ON people
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- -----------------------------------------------------------------------------
-- 2. DOCUMENTS: Raw source of truth (notes, PDFs, photos, emails)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS documents (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    source_type     TEXT NOT NULL CHECK (source_type IN ('note', 'pdf', 'photo', 'email', 'audio', 'other')),
    title           TEXT,
    raw_text        TEXT NOT NULL,
    summary         TEXT,
    s3_bucket       TEXT,
    s3_key          TEXT,
    mime_type       TEXT,
    content_hash    TEXT UNIQUE,
    doc_date        TIMESTAMPTZ,
    ingested_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    ingested_by     TEXT,
    category        TEXT,
    people          TEXT[] NOT NULL DEFAULT '{}',
    tags            TEXT[] NOT NULL DEFAULT '{}',
    metadata        JSONB NOT NULL DEFAULT '{}'::jsonb,
    status          TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'processing', 'processed', 'failed')),
    error_message   TEXT,
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_documents_doc_date
    ON documents (doc_date DESC NULLS LAST);
CREATE INDEX IF NOT EXISTS idx_documents_ingested_at
    ON documents (ingested_at DESC);
CREATE INDEX IF NOT EXISTS idx_documents_category
    ON documents (category);
CREATE INDEX IF NOT EXISTS idx_documents_status
    ON documents (status);
CREATE INDEX IF NOT EXISTS idx_documents_people_gin
    ON documents USING GIN (people);
CREATE INDEX IF NOT EXISTS idx_documents_tags_gin
    ON documents USING GIN (tags);
CREATE INDEX IF NOT EXISTS idx_documents_metadata_gin
    ON documents USING GIN (metadata);
CREATE INDEX IF NOT EXISTS idx_documents_title_trgm
    ON documents USING GIN (title gin_trgm_ops);

DROP TRIGGER IF EXISTS trg_documents_updated_at ON documents;
CREATE TRIGGER trg_documents_updated_at
    BEFORE UPDATE ON documents
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- -----------------------------------------------------------------------------
-- 3. CHUNKS: Hybrid retrieval (dense 768-d vectors + full-text + fuzzy trigrams)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS chunks (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    document_id     UUID NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    chunk_index     INTEGER NOT NULL,
    content         TEXT NOT NULL,
    embedding       vector(768),
    embedding_model TEXT NOT NULL,
    tsv             tsvector GENERATED ALWAYS AS (to_tsvector('english', content)) STORED,
    metadata        JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (document_id, chunk_index)
);

CREATE INDEX IF NOT EXISTS idx_chunks_document_id
    ON chunks (document_id);
CREATE INDEX IF NOT EXISTS idx_chunks_embedding_hnsw
    ON chunks USING hnsw (embedding vector_cosine_ops)
    WITH (m = 16, ef_construction = 64);
CREATE INDEX IF NOT EXISTS idx_chunks_tsv_gin
    ON chunks USING GIN (tsv);
CREATE INDEX IF NOT EXISTS idx_chunks_content_trgm
    ON chunks USING GIN (content gin_trgm_ops);

-- -----------------------------------------------------------------------------
-- 4. EVENTS: Structured dated timeline for temporal & factual queries
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS events (
    id                   UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    document_id          UUID REFERENCES documents(id) ON DELETE CASCADE,
    event_date           DATE NOT NULL,
    event_time           TIMESTAMPTZ,
    date_precision       TEXT NOT NULL DEFAULT 'day' CHECK (date_precision IN ('day', 'month', 'year')),
    people               TEXT[] NOT NULL DEFAULT '{}',
    category             TEXT NOT NULL,
    title                TEXT NOT NULL,
    provider_or_location TEXT,
    details              TEXT,
    embedding            vector(768),
    embedding_model      TEXT,
    metadata             JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at           TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_events_event_date
    ON events (event_date DESC);
CREATE INDEX IF NOT EXISTS idx_events_category_date
    ON events (category, event_date DESC);
CREATE INDEX IF NOT EXISTS idx_events_people_gin
    ON events USING GIN (people);
CREATE INDEX IF NOT EXISTS idx_events_title_trgm
    ON events USING GIN (title gin_trgm_ops);
CREATE INDEX IF NOT EXISTS idx_events_provider_trgm
    ON events USING GIN (provider_or_location gin_trgm_ops);
CREATE INDEX IF NOT EXISTS idx_events_embedding_hnsw
    ON events USING hnsw (embedding vector_cosine_ops)
    WITH (m = 16, ef_construction = 64);
