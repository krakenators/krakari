-- =============================================================================
-- 002_ontology_and_chat.sql
-- Household Ontology (`entities`), entity tagging on documents/events,
-- and per-user persisted chat threads/messages.
-- =============================================================================

-- -----------------------------------------------------------------------------
-- 1. ENTITIES: Household Ontology (generalizes `people`)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS entities (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    entity_type     TEXT NOT NULL CHECK (
                        entity_type IN ('person', 'pet', 'vehicle', 'asset', 'provider', 'place', 'policy', 'concept')
                    ),
    canonical_name  TEXT NOT NULL UNIQUE,
    aliases         TEXT[] NOT NULL DEFAULT '{}',
    description     TEXT,
    attributes      JSONB NOT NULL DEFAULT '{}'::jsonb,
    is_core         BOOLEAN NOT NULL DEFAULT false,
    embedding       vector(768),
    embedding_model TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_entities_type
    ON entities (entity_type);
CREATE INDEX IF NOT EXISTS idx_entities_core
    ON entities (is_core) WHERE is_core = true;
CREATE INDEX IF NOT EXISTS idx_entities_aliases_gin
    ON entities USING GIN (aliases);
CREATE INDEX IF NOT EXISTS idx_entities_attrs_gin
    ON entities USING GIN (attributes);
CREATE INDEX IF NOT EXISTS idx_entities_name_trgm
    ON entities USING GIN (canonical_name gin_trgm_ops);
CREATE INDEX IF NOT EXISTS idx_entities_embedding_hnsw
    ON entities USING hnsw (embedding vector_cosine_ops)
    WITH (m = 16, ef_construction = 64);

DROP TRIGGER IF EXISTS trg_entities_updated_at ON entities;
CREATE TRIGGER trg_entities_updated_at
    BEFORE UPDATE ON entities
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- Migrate existing rows from `people` into `entities` (idempotent)
INSERT INTO entities (
    id, entity_type, canonical_name, aliases, description, attributes, is_core, created_at, updated_at
)
SELECT
    p.id,
    CASE WHEN lower(COALESCE(p.relationship, '')) = 'pet' THEN 'pet' ELSE 'person' END,
    p.canonical_name,
    p.aliases,
    p.relationship,
    jsonb_strip_nulls(
        jsonb_build_object(
            'birth_date', p.birth_date,
            'notes', p.notes,
            'relationship', p.relationship
        )
    ),
    true,
    p.created_at,
    p.updated_at
FROM people p
ON CONFLICT (canonical_name) DO NOTHING;

-- -----------------------------------------------------------------------------
-- 2. ENRICH DOCUMENTS & EVENTS WITH GENERAL ENTITIES ARRAY
-- -----------------------------------------------------------------------------
ALTER TABLE documents
    ADD COLUMN IF NOT EXISTS entities TEXT[] NOT NULL DEFAULT '{}';

CREATE INDEX IF NOT EXISTS idx_documents_entities_gin
    ON documents USING GIN (entities);

UPDATE documents
SET entities = people
WHERE cardinality(entities) = 0 AND cardinality(people) > 0;

ALTER TABLE events
    ADD COLUMN IF NOT EXISTS entities TEXT[] NOT NULL DEFAULT '{}';

CREATE INDEX IF NOT EXISTS idx_events_entities_gin
    ON events USING GIN (entities);

UPDATE events
SET entities = people
WHERE cardinality(entities) = 0 AND cardinality(people) > 0;

-- -----------------------------------------------------------------------------
-- 3. PER-USER SAVED CHAT HISTORY (`chat_threads` & `chat_messages`)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS chat_threads (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    owner_user      TEXT NOT NULL,
    title           TEXT NOT NULL DEFAULT 'New Chat',
    tuning_context  JSONB NOT NULL DEFAULT '{}'::jsonb,
    is_shared       BOOLEAN NOT NULL DEFAULT false,
    archived        BOOLEAN NOT NULL DEFAULT false,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_chat_threads_owner_updated
    ON chat_threads (owner_user, updated_at DESC)
    WHERE archived = false;

DROP TRIGGER IF EXISTS trg_chat_threads_updated_at ON chat_threads;
CREATE TRIGGER trg_chat_threads_updated_at
    BEFORE UPDATE ON chat_threads
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE TABLE IF NOT EXISTS chat_messages (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    thread_id       UUID NOT NULL REFERENCES chat_threads(id) ON DELETE CASCADE,
    role            TEXT NOT NULL CHECK (role IN ('user', 'assistant', 'system')),
    content         TEXT NOT NULL,
    sources         JSONB NOT NULL DEFAULT '[]'::jsonb,
    tool_calls      JSONB NOT NULL DEFAULT '[]'::jsonb,
    metadata        JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_chat_messages_thread_created
    ON chat_messages (thread_id, created_at ASC);
