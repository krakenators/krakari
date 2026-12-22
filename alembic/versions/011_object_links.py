"""Add generalized bi-directional object_links table (Phase 4C).

Revision ID: 011_object_links
Revises: 010_kitchen_deals
Create Date: 2026-12-19
"""

from pathlib import Path

from alembic import op

revision = "011_object_links"
down_revision = "010_kitchen_deals"
branch_labels = None
depends_on = None


def upgrade() -> None:
    sql_path = Path(__file__).resolve().parents[2] / "migrations" / "011_object_links.sql"
    op.execute(sql_path.read_text(encoding="utf-8"))


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS object_links;")
