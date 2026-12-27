"""Add gmail_sync_suggestions table for 1-tap Gmail relevance triage review.

Revision ID: 015_gmail_sync_suggestions
Revises: 014_shared_connectors
Create Date: 2026-12-26
"""

from pathlib import Path

from alembic import op

revision = "015_gmail_sync_suggestions"
down_revision = "014_shared_connectors"
branch_labels = None
depends_on = None


def upgrade() -> None:
    sql_path = Path(__file__).resolve().parents[2] / "migrations" / "015_gmail_sync_suggestions.sql"
    op.execute(sql_path.read_text(encoding="utf-8"))


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS gmail_sync_suggestions;")
