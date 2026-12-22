-- 008_notifications_and_preferences.sql
-- Per-user notification preferences (daily digest + real-time reminders),
-- native PWA Web Push subscriptions, and notification delivery audit log.

CREATE TABLE IF NOT EXISTS user_notification_preferences (
    username TEXT PRIMARY KEY,
    digest_enabled BOOLEAN NOT NULL DEFAULT false,
    digest_time TEXT NOT NULL DEFAULT '07:30',
    timezone TEXT NOT NULL DEFAULT 'America/New_York',
    digest_days TEXT[] NOT NULL DEFAULT ARRAY['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun'],
    reminders_enabled BOOLEAN NOT NULL DEFAULT true,
    email_enabled BOOLEAN NOT NULL DEFAULT false,
    email_address TEXT,
    ntfy_enabled BOOLEAN NOT NULL DEFAULT false,
    ntfy_topic TEXT,
    webpush_enabled BOOLEAN NOT NULL DEFAULT false,
    include_calendar BOOLEAN NOT NULL DEFAULT true,
    include_tasks BOOLEAN NOT NULL DEFAULT true,
    include_pantry BOOLEAN NOT NULL DEFAULT true,
    include_upcoming BOOLEAN NOT NULL DEFAULT true,
    last_digest_sent_on DATE,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS push_subscriptions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    username TEXT NOT NULL,
    endpoint TEXT NOT NULL UNIQUE,
    p256dh TEXT NOT NULL,
    auth TEXT NOT NULL,
    user_agent TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_used_at TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_push_subscriptions_username
    ON push_subscriptions (lower(username));

CREATE TABLE IF NOT EXISTS notification_deliveries (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    username TEXT NOT NULL,
    kind TEXT NOT NULL,
    channel TEXT NOT NULL,
    status TEXT NOT NULL,
    subject TEXT,
    error_message TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_notification_deliveries_user_created
    ON notification_deliveries (lower(username), created_at DESC);
