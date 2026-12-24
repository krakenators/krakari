"""Add encrypted pii_entity_tokens vault table (Phase 5B Privacy Shield).

Revision ID: 012_pii_vault_tokens
Revises: 011_object_links
Create Date: 2026-12-24
"""

from pathlib import Path

from alembic import op

revision = "012_pii_vault_tokens"
down_revision = "011_object_links"
branch_labels = None
depends_on = None


def upgrade() -> None:
    sql_path = Path(__file__).resolve().parents[2] / "migrations" / "012_pii_vault_tokens.sql"
    op.execute(sql_path.read_text(encoding="utf-8"))


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS pii_entity_tokens;")
