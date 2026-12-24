"""Add connector sync config/cursor JSONB and domain_events outbox (Phase 2E/3).

Revision ID: 013_connector_sync_and_events
Revises: 012_pii_vault_tokens
Create Date: 2026-12-24
"""

from pathlib import Path

from alembic import op

revision = "013_connector_sync_and_events"
down_revision = "012_pii_vault_tokens"
branch_labels = None
depends_on = None


def upgrade() -> None:
    sql_path = Path(__file__).resolve().parents[2] / "migrations" / "013_connector_sync_and_events.sql"
    op.execute(sql_path.read_text(encoding="utf-8"))


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS domain_events;")
    op.execute(
        """
        ALTER TABLE user_connectors
            DROP COLUMN IF EXISTS sync_cursor,
            DROP COLUMN IF EXISTS config;
        """
    )
