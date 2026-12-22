-- Migration 007: Built-in Portable Auth (Password Hashes + HttpOnly DB Sessions)
-- Enables zero-proxy self-hosting (`AUTH_MODE=builtin`) with first-run admin setup.

ALTER TABLE household_members
    ADD COLUMN IF NOT EXISTS password_hash TEXT;

CREATE TABLE IF NOT EXISTS user_sessions (
    token_hash  TEXT PRIMARY KEY,
    username    TEXT NOT NULL,
    expires_at  TIMESTAMPTZ NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    user_agent  TEXT
);

CREATE INDEX IF NOT EXISTS idx_user_sessions_expires_at
    ON user_sessions (expires_at);

CREATE INDEX IF NOT EXISTS idx_user_sessions_username
    ON user_sessions (lower(username));
