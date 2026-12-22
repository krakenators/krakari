"""Initial family_brain schema (people, documents, chunks, events).

Revision ID: 001_initial_schema
Revises:
Create Date: 2026-11-29
"""

from pathlib import Path

from alembic import op

revision = "001_initial_schema"
down_revision = None
branch_labels = None
depends_on = None

SQL_FILE = Path(__file__).resolve().parents[2] / "migrations" / "001_initial_schema.sql"


def upgrade() -> None:
    op.execute(SQL_FILE.read_text(encoding="utf-8"))


def downgrade() -> None:
    op.execute(
        """
        DROP TABLE IF EXISTS events;
        DROP TABLE IF EXISTS chunks;
        DROP TABLE IF EXISTS documents;
        DROP TABLE IF EXISTS people;
        DROP FUNCTION IF EXISTS set_updated_at();
        """
    )
