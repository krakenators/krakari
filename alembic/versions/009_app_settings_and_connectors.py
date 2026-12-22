"""Add app_settings (auto-bootstrapped instance secrets) and user_connectors (OAuth2 vault).

Revision ID: 009_settings_and_connectors
Revises: 008_notifications_and_prefs
Create Date: 2026-12-15
"""

from pathlib import Path

from alembic import op

revision = "009_settings_and_connectors"
down_revision = "008_notifications_and_prefs"
branch_labels = None
depends_on = None


def upgrade() -> None:
    sql_path = Path(__file__).resolve().parents[2] / "migrations" / "009_app_settings_and_connectors.sql"
    op.execute(sql_path.read_text(encoding="utf-8"))


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS user_connectors;")
    op.execute("DROP TABLE IF EXISTS app_settings;")
