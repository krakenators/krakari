-- =============================================================================
-- 004_circles_tasks_and_kitchen.sql
-- Phase 2B & 2C:
--   1. Configurable Household Circles & Domain Isolation (`documents.domain`,
--      generalized `documents.visibility`, `household_members`, `household_settings`).
--   2. Actionable Tasks, Deadlines & Open Loops (`tasks`).
--   3. Kitchen Workspace: Running Lists (`lists`, `list_items`) &
--      Pantry / Fridge / Backstock Inventory (`pantry_items`).
-- =============================================================================

-- 1. Generalize `documents.visibility` to support configurable circles
--    ('private', 'parents', 'admins', 'household', or any custom circle slug)
--    and add `documents.domain` ('household' default, 'kitchen' for recipes, etc.)
ALTER TABLE documents DROP CONSTRAINT IF EXISTS documents_visibility_check;
ALTER TABLE documents
    ADD CONSTRAINT documents_visibility_check
    CHECK (visibility ~ '^[a-z0-9_-]{2,32}$');

ALTER TABLE documents
    ADD COLUMN IF NOT EXISTS domain TEXT NOT NULL DEFAULT 'household';

CREATE INDEX IF NOT EXISTS idx_documents_domain_visibility
    ON documents (domain, visibility, owner_user);

-- 2. Configurable Household Members & Settings (multi-family / self-host ready)
CREATE TABLE IF NOT EXISTS household_members (
    username     TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    circles      TEXT[] NOT NULL DEFAULT ARRAY['household'],
    is_admin     BOOLEAN NOT NULL DEFAULT false,
    active       BOOLEAN NOT NULL DEFAULT true,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

DROP TRIGGER IF EXISTS trg_household_members_updated_at ON household_members;
CREATE TRIGGER trg_household_members_updated_at
    BEFORE UPDATE ON household_members
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE TABLE IF NOT EXISTS household_settings (
    key        TEXT PRIMARY KEY,
    value      JSONB NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

DROP TRIGGER IF EXISTS trg_household_settings_updated_at ON household_settings;
CREATE TRIGGER trg_household_settings_updated_at
    BEFORE UPDATE ON household_settings
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- Seed default circles & domain policies idempotently
INSERT INTO household_settings (key, value)
VALUES (
    'circles',
    '["household", "parents", "private"]'::jsonb
),
(
    'domain_policies',
    '{
        "household": {"default_visibility": "household", "allowed_circles": ["household"]},
        "kitchen":   {"default_visibility": "household", "allowed_circles": ["household"]},
        "research":  {"default_visibility": "parents",   "allowed_circles": ["parents", "household"]},
        "health":    {"default_visibility": "private",   "allowed_circles": ["parents", "household"]},
        "finance":   {"default_visibility": "parents",   "allowed_circles": ["parents"]}
    }'::jsonb
)
ON CONFLICT (key) DO NOTHING;

INSERT INTO household_members (username, display_name, circles, is_admin)
VALUES
    ('alex', 'Alex', ARRAY['admins', 'parents', 'household'], true),
    ('sam',  'Sam',  ARRAY['parents', 'household'], false)
ON CONFLICT (username) DO NOTHING;

-- 3. Tasks, Deadlines & Open Loops (`tasks`)
CREATE TABLE IF NOT EXISTS tasks (
    id                 UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    title              TEXT NOT NULL,
    notes              TEXT,
    checklist          JSONB NOT NULL DEFAULT '[]'::jsonb,
    status             TEXT NOT NULL DEFAULT 'open'
        CHECK (status IN ('open', 'snoozed', 'done')),
    priority           TEXT NOT NULL DEFAULT 'normal'
        CHECK (priority IN ('low', 'normal', 'high')),
    due_at             TIMESTAMPTZ,
    remind_at          TIMESTAMPTZ,
    snoozed_until      TIMESTAMPTZ,
    recurrence         TEXT,
    assignee           TEXT NOT NULL DEFAULT 'Household',
    visibility         TEXT NOT NULL DEFAULT 'household'
        CHECK (visibility ~ '^[a-z0-9_-]{2,32}$'),
    owner_user         TEXT NOT NULL,
    entities           TEXT[] NOT NULL DEFAULT '{}',
    source_document_id UUID REFERENCES documents(id) ON DELETE SET NULL,
    source_thread_id   UUID REFERENCES chat_threads(id) ON DELETE SET NULL,
    notified_at        TIMESTAMPTZ,
    completed_at       TIMESTAMPTZ,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at         TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_tasks_status_due
    ON tasks (status, due_at ASC NULLS LAST, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_tasks_visibility_owner
    ON tasks (visibility, owner_user, assignee);

DROP TRIGGER IF EXISTS trg_tasks_updated_at ON tasks;
CREATE TRIGGER trg_tasks_updated_at
    BEFORE UPDATE ON tasks
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- 4. Running Lists (`lists` & `list_items`) — fast SQL CRUD, zero embedding overhead
CREATE TABLE IF NOT EXISTS lists (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    name        TEXT NOT NULL,
    slug        TEXT NOT NULL UNIQUE,
    list_type   TEXT NOT NULL DEFAULT 'shopping'
        CHECK (list_type IN ('shopping', 'packing', 'general')),
    visibility  TEXT NOT NULL DEFAULT 'household'
        CHECK (visibility ~ '^[a-z0-9_-]{2,32}$'),
    owner_user  TEXT NOT NULL DEFAULT 'Household',
    icon        TEXT,
    archived    BOOLEAN NOT NULL DEFAULT false,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

DROP TRIGGER IF EXISTS trg_lists_updated_at ON lists;
CREATE TRIGGER trg_lists_updated_at
    BEFORE UPDATE ON lists
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE TABLE IF NOT EXISTS list_items (
    id               UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    list_id          UUID NOT NULL REFERENCES lists(id) ON DELETE CASCADE,
    name             TEXT NOT NULL,
    quantity         TEXT,
    section          TEXT NOT NULL DEFAULT 'Other',
    checked          BOOLEAN NOT NULL DEFAULT false,
    notes            TEXT,
    added_by         TEXT,
    source_recipe_id UUID REFERENCES documents(id) ON DELETE SET NULL,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_list_items_list_checked
    ON list_items (list_id, checked, section, created_at DESC);

DROP TRIGGER IF EXISTS trg_list_items_updated_at ON list_items;
CREATE TRIGGER trg_list_items_updated_at
    BEFORE UPDATE ON list_items
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- Seed default running lists idempotently
INSERT INTO lists (name, slug, list_type, icon)
VALUES
    ('Groceries',  'groceries',  'shopping', 'shopping-cart'),
    ('Costco',     'costco',     'shopping', 'package'),
    ('Home Depot', 'home-depot', 'shopping', 'wrench')
ON CONFLICT (slug) DO NOTHING;

-- 5. Pantry, Fridge & Backstock Inventory (`pantry_items`)
CREATE TABLE IF NOT EXISTS pantry_items (
    id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    name          TEXT NOT NULL,
    location      TEXT NOT NULL DEFAULT 'pantry'
        CHECK (location IN ('pantry', 'fridge', 'freezer', 'backstock', 'garage', 'other')),
    status        TEXT NOT NULL DEFAULT 'in_stock'
        CHECK (status IN ('in_stock', 'low', 'out')),
    quantity_note TEXT,
    expires_at    DATE,
    purchased_at  DATE,
    source_store  TEXT,
    notes         TEXT,
    visibility    TEXT NOT NULL DEFAULT 'household'
        CHECK (visibility ~ '^[a-z0-9_-]{2,32}$'),
    owner_user    TEXT NOT NULL DEFAULT 'Household',
    updated_by    TEXT,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_pantry_items_status_expires
    ON pantry_items (status, expires_at ASC NULLS LAST, location);

CREATE INDEX IF NOT EXISTS idx_pantry_items_name_trgm
    ON pantry_items USING GIN (name gin_trgm_ops);

DROP TRIGGER IF EXISTS trg_pantry_items_updated_at ON pantry_items;
CREATE TRIGGER trg_pantry_items_updated_at
    BEFORE UPDATE ON pantry_items
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();
