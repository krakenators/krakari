-- Migration 010: Isolated Kitchen Deals & Circulars (Phase 4B)
-- Stored in a dedicated table completely separate from household `documents`/`events`
-- so weekly grocery circulars & expired promotions never clutter main household records.

CREATE TABLE IF NOT EXISTS kitchen_deals (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    store TEXT NOT NULL,
    item_name TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'general',
    sale_price TEXT,
    regular_price TEXT,
    unit TEXT,
    notes TEXT,
    valid_from DATE,
    valid_until DATE,
    source_label TEXT,
    visibility TEXT NOT NULL DEFAULT 'household',
    owner_user TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_kitchen_deals_valid_until
    ON kitchen_deals (valid_until);

CREATE INDEX IF NOT EXISTS idx_kitchen_deals_store_lower
    ON kitchen_deals (lower(store));

CREATE INDEX IF NOT EXISTS idx_kitchen_deals_visibility
    ON kitchen_deals (visibility, lower(COALESCE(owner_user, '')));
