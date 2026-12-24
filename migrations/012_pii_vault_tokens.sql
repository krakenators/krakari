-- Phase 5B Privacy Shield: Encrypted reversible PII token vault.
-- Stores ONLY encrypted ciphertext + deterministic HMAC lookup hashes (never plaintext PII).
-- Tokens automatically expire via `expires_at` TTL for minimal retention.

CREATE TABLE IF NOT EXISTS pii_entity_tokens (
    id                UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    placeholder       TEXT NOT NULL,
    entity_type       TEXT NOT NULL,
    hmac_hash         TEXT NOT NULL,
    ciphertext        TEXT NOT NULL,
    domain            TEXT NOT NULL DEFAULT 'household',
    expires_at        TIMESTAMPTZ NOT NULL,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (entity_type, hmac_hash)
);

CREATE INDEX IF NOT EXISTS idx_pii_entity_tokens_expires_at
    ON pii_entity_tokens (expires_at);
