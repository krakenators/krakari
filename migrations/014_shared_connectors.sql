-- Migration 014: Shared Household / Circle-Scoped OAuth2 Connectors
-- Enables Admin-managed shared accounts (e.g. family Gmail & Calendar) scoped to
-- configurable household circles ('household', 'parents', or custom circles) alongside
-- personal per-user connections.

ALTER TABLE user_connectors
    ADD COLUMN IF NOT EXISTS scope TEXT NOT NULL DEFAULT 'personal',
    ADD COLUMN IF NOT EXISTS label TEXT;

ALTER TABLE user_connectors
    DROP CONSTRAINT IF EXISTS user_connectors_username_provider_key;

CREATE UNIQUE INDEX IF NOT EXISTS idx_user_connectors_personal_unique
    ON user_connectors (lower(username), provider)
    WHERE scope = 'personal';

CREATE UNIQUE INDEX IF NOT EXISTS idx_user_connectors_shared_email_unique
    ON user_connectors (provider, lower(account_email))
    WHERE scope <> 'personal' AND account_email IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_user_connectors_scope_provider
    ON user_connectors (scope, provider);
