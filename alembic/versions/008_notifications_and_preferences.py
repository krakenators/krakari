"""Add per-user notification preferences, PWA Web Push subscriptions, and delivery log.

Revision ID: 008_notifications_and_prefs
Revises: 007_builtin_auth_sessions
Create Date: 2026-12-14
"""

from pathlib import Path

from alembic import op

revision = "008_notifications_and_prefs"
down_revision = "007_builtin_auth_sessions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    sql_path = Path(__file__).resolve().parents[2] / "migrations" / "008_notifications_and_preferences.sql"
    op.execute(sql_path.read_text(encoding="utf-8"))


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS notification_deliveries;")
    op.execute("DROP TABLE IF EXISTS push_subscriptions;")
    op.execute("DROP TABLE IF EXISTS user_notification_preferences;")
