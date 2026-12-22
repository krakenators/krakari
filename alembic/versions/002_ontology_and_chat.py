"""Household ontology (entities), entity arrays on documents/events, and chat history.

Revision ID: 002_ontology_and_chat
Revises: 001_initial_schema
Create Date: 2026-12-06
"""

from pathlib import Path

from alembic import op

revision = "002_ontology_and_chat"
down_revision = "001_initial_schema"
branch_labels = None
depends_on = None

SQL_FILE = Path(__file__).resolve().parents[2] / "migrations" / "002_ontology_and_chat.sql"


def upgrade() -> None:
    op.execute(SQL_FILE.read_text(encoding="utf-8"))


def downgrade() -> None:
    op.execute(
        """
        DROP TABLE IF EXISTS chat_messages;
        DROP TABLE IF EXISTS chat_threads;
        DROP INDEX IF EXISTS idx_events_entities_gin;
        ALTER TABLE events DROP COLUMN IF EXISTS entities;
        DROP INDEX IF EXISTS idx_documents_entities_gin;
        ALTER TABLE documents DROP COLUMN IF EXISTS entities;
        DROP TABLE IF EXISTS entities;
        """
    )
