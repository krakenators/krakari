-- Migration 009: Auto-bootstrapped instance settings & encrypted per-user OAuth2 connectors (Phase 2E)

CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    encrypted BOOLEAN NOT NULL DEFAULT FALSE,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS user_connectors (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    username TEXT NOT NULL,
    provider TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'connected'
        CHECK (status IN ('connected', 'needs_reauth', 'disconnected')),
    account_email TEXT,
    account_name TEXT,
    scopes TEXT[] NOT NULL DEFAULT '{}',
    encrypted_tokens TEXT NOT NULL,
    expires_at TIMESTAMPTZ,
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (username, provider)
);

CREATE INDEX IF NOT EXISTS idx_user_connectors_username_lower
    ON user_connectors (lower(username), provider);
