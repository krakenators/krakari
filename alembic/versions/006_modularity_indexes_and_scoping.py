"""Add missing events/tasks/documents indexes and domain/visibility scoping on entities & chat_threads.

Revision ID: 006_modularity_indexes_and_scoping
Revises: 005_mcp_pending_actions
Create Date: 2026-12-13
"""

from pathlib import Path

from alembic import op

revision = "006_modularity_and_scoping"
down_revision = "005_mcp_pending_actions"
branch_labels = None
depends_on = None

SQL_FILE = Path(__file__).resolve().parents[2] / "migrations" / "006_modularity_indexes_and_scoping.sql"


def upgrade() -> None:
    op.execute(SQL_FILE.read_text(encoding="utf-8"))


def downgrade() -> None:
    op.execute(
        """
        DROP INDEX IF EXISTS idx_chat_threads_owner_domain;
        ALTER TABLE chat_threads DROP COLUMN IF EXISTS domain;
        DROP INDEX IF EXISTS idx_entities_domain_visibility;
        ALTER TABLE entities DROP COLUMN IF EXISTS owner_user;
        ALTER TABLE entities DROP COLUMN IF EXISTS visibility;
        ALTER TABLE entities DROP COLUMN IF EXISTS domain;
        DROP INDEX IF EXISTS idx_documents_domain_visibility;
        DROP INDEX IF EXISTS idx_tasks_entities_gin;
        DROP INDEX IF EXISTS idx_tasks_status_snoozed;
        DROP INDEX IF EXISTS idx_events_document_id;
        """
    )
