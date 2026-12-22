"""Extensible pipe foundation: external IDs, visibility scoping, ingest_jobs queue, and sync_cursors.

Revision ID: 003_pipes_queue_and_scoping
Revises: 002_ontology_and_chat
Create Date: 2026-12-11
"""

from pathlib import Path

from alembic import op

revision = "003_pipes_queue_and_scoping"
down_revision = "002_ontology_and_chat"
branch_labels = None
depends_on = None

SQL_FILE = Path(__file__).resolve().parents[2] / "migrations" / "003_pipes_queue_and_scoping.sql"


def upgrade() -> None:
    op.execute(SQL_FILE.read_text(encoding="utf-8"))


def downgrade() -> None:
    op.execute(
        """
        DROP TABLE IF EXISTS sync_cursors;
        DROP TABLE IF EXISTS ingest_jobs;
        DROP INDEX IF EXISTS idx_documents_visibility_owner;
        DROP INDEX IF EXISTS idx_documents_parent;
        DROP INDEX IF EXISTS idx_documents_external_unique;
        ALTER TABLE documents
            DROP COLUMN IF EXISTS progress_detail,
            DROP COLUMN IF EXISTS progress_stage,
            DROP COLUMN IF EXISTS owner_user,
            DROP COLUMN IF EXISTS visibility,
            DROP COLUMN IF EXISTS supersedes_document_id,
            DROP COLUMN IF EXISTS parent_document_id,
            DROP COLUMN IF EXISTS external_url,
            DROP COLUMN IF EXISTS external_id,
            DROP COLUMN IF EXISTS external_source;
        """
    )
