-- Migration 006: Modularity Indexes & Multi-Workspace Scoping
-- Idempotent additive schema upgrades for scaling across Household, Kitchen, Research, Health, and Finance.

-- 1. Missing high-traffic indexes (fixes full scans on document open, thread hydration & task polling)
CREATE INDEX IF NOT EXISTS idx_events_document_id
    ON events (document_id);

CREATE INDEX IF NOT EXISTS idx_tasks_status_snoozed
    ON tasks (status, snoozed_until);

CREATE INDEX IF NOT EXISTS idx_tasks_entities_gin
    ON tasks USING GIN (entities);

CREATE INDEX IF NOT EXISTS idx_documents_domain_visibility
    ON documents (domain, visibility);

-- 2. Domain & visibility isolation on `entities` (prevents Research/Finance/Health entities polluting Household Directory)
ALTER TABLE entities
    ADD COLUMN IF NOT EXISTS domain TEXT NOT NULL DEFAULT 'household';

ALTER TABLE entities
    ADD COLUMN IF NOT EXISTS visibility TEXT NOT NULL DEFAULT 'household';

ALTER TABLE entities
    ADD COLUMN IF NOT EXISTS owner_user TEXT;

CREATE INDEX IF NOT EXISTS idx_entities_domain_visibility
    ON entities (domain, visibility);

-- 3. Workspace/domain scoping on `chat_threads`
ALTER TABLE chat_threads
    ADD COLUMN IF NOT EXISTS domain TEXT NOT NULL DEFAULT 'household';

CREATE INDEX IF NOT EXISTS idx_chat_threads_owner_domain
    ON chat_threads (lower(owner_user), domain, updated_at DESC);
