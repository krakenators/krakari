-- 015_gmail_sync_suggestions.sql
-- Lightweight 1-tap review queue for unlabeled inbox emails flagged as household-relevant
-- by the Gmail sync metadata classifier (zero email bodies persisted until approved).

CREATE TABLE IF NOT EXISTS gmail_sync_suggestions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    connector_id UUID REFERENCES user_connectors(id) ON DELETE CASCADE,
    owner_user TEXT NOT NULL,
    visibility TEXT NOT NULL DEFAULT 'private',
    account_email TEXT,
    account_label TEXT,
    message_id TEXT NOT NULL,
    thread_id TEXT,
    external_id TEXT NOT NULL,
    external_url TEXT,
    sender TEXT NOT NULL DEFAULT '',
    subject TEXT NOT NULL DEFAULT '',
    message_date TEXT NOT NULL DEFAULT '',
    snippet TEXT NOT NULL DEFAULT '',
    triage_category TEXT,
    triage_reason TEXT,
    status TEXT NOT NULL DEFAULT 'pending',
    document_id UUID REFERENCES documents(id) ON DELETE SET NULL,
    acted_by TEXT,
    acted_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_gmail_sync_suggestions_ext_owner
    ON gmail_sync_suggestions (external_id, lower(owner_user));

CREATE INDEX IF NOT EXISTS idx_gmail_sync_suggestions_status_vis
    ON gmail_sync_suggestions (status, visibility, created_at DESC);
