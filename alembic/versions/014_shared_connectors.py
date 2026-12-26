"""Add shared household/circle scope and label to user_connectors.

Revision ID: 014_shared_connectors
Revises: 013_connector_sync_and_events
Create Date: 2026-12-26
"""

from pathlib import Path

from alembic import op

revision = "014_shared_connectors"
down_revision = "013_connector_sync_and_events"
branch_labels = None
depends_on = None


def upgrade() -> None:
    sql_path = Path(__file__).resolve().parents[2] / "migrations" / "014_shared_connectors.sql"
    op.execute(sql_path.read_text(encoding="utf-8"))


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS idx_user_connectors_scope_provider;")
    op.execute("DROP INDEX IF EXISTS idx_user_connectors_shared_email_unique;")
    op.execute("DROP INDEX IF EXISTS idx_user_connectors_personal_unique;")
    op.execute("DELETE FROM user_connectors WHERE scope <> 'personal';")
    op.execute(
        """
        ALTER TABLE user_connectors
            DROP COLUMN IF EXISTS label,
            DROP COLUMN IF EXISTS scope;
        """
    )
    op.execute(
        """
        ALTER TABLE user_connectors
            ADD CONSTRAINT user_connectors_username_provider_key UNIQUE (username, provider);
        """
    )
