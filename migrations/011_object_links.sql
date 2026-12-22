-- Migration 011: Generalized Bi-Directional Internal Object Links (Phase 4C)
-- Enables live typed relationships across household objects (e.g. list_item -> kitchen_deal,
-- list_item -> recipe, task -> document/entity) with automatic deal-expiry filtering
-- and effortless Context Dossier aggregation.

CREATE TABLE IF NOT EXISTS object_links (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    source_type TEXT NOT NULL,
    source_id UUID NOT NULL,
    target_type TEXT NOT NULL,
    target_id UUID NOT NULL,
    relation TEXT NOT NULL DEFAULT 'related_to',
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (source_type, source_id, target_type, target_id, relation)
);

CREATE INDEX IF NOT EXISTS idx_object_links_source
    ON object_links (source_type, source_id);

CREATE INDEX IF NOT EXISTS idx_object_links_target
    ON object_links (target_type, target_id);
