-- Phase 2D: Generic MCP Client & Confirmation Safety Rail
-- Stores mutating MCP tool proposals (e.g., creating Google Calendar events, drafting/sending emails)
-- so they never execute silently, survive page reloads/restarts, and enforce strict owner approval.

CREATE TABLE IF NOT EXISTS mcp_pending_actions (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    thread_id       UUID REFERENCES chat_threads(id) ON DELETE SET NULL,
    owner_user      TEXT NOT NULL,
    server_name     TEXT NOT NULL,
    server_label    TEXT,
    tool_name       TEXT NOT NULL,
    namespaced_tool TEXT NOT NULL,
    summary         TEXT NOT NULL,
    arguments       JSONB NOT NULL DEFAULT '{}'::jsonb,
    status          TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'executed', 'cancelled', 'failed', 'expired')),
    result_payload  JSONB,
    error_message   TEXT,
    expires_at      TIMESTAMPTZ NOT NULL DEFAULT (now() + interval '24 hours'),
    decided_at      TIMESTAMPTZ,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_mcp_pending_actions_owner_status
    ON mcp_pending_actions (lower(owner_user), status, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_mcp_pending_actions_thread
    ON mcp_pending_actions (thread_id, created_at DESC)
    WHERE thread_id IS NOT NULL;
