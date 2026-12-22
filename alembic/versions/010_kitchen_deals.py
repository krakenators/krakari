"""Add isolated kitchen_deals table for weekly grocery circulars & auto-expiring deals (Phase 4B).

Revision ID: 010_kitchen_deals
Revises: 009_settings_and_connectors
Create Date: 2026-12-16
"""

from pathlib import Path

from alembic import op

revision = "010_kitchen_deals"
down_revision = "009_settings_and_connectors"
branch_labels = None
depends_on = None


def upgrade() -> None:
    sql_path = Path(__file__).resolve().parents[2] / "migrations" / "010_kitchen_deals.sql"
    op.execute(sql_path.read_text(encoding="utf-8"))


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS kitchen_deals;")
