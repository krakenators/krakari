"""Configurable household circles/permissions, tasks/open loops, and kitchen lists/pantry/domain.

Revision ID: 004_circles_tasks_and_kitchen
Revises: 003_pipes_queue_and_scoping
Create Date: 2026-12-12
"""

from pathlib import Path

from alembic import op

revision = "004_circles_tasks_and_kitchen"
down_revision = "003_pipes_queue_and_scoping"
branch_labels = None
depends_on = None

SQL_FILE = Path(__file__).resolve().parents[2] / "migrations" / "004_circles_tasks_and_kitchen.sql"


def upgrade() -> None:
    op.execute(SQL_FILE.read_text(encoding="utf-8"))


def downgrade() -> None:
    op.execute(
        """
        DROP TABLE IF EXISTS pantry_items;
        DROP TABLE IF EXISTS list_items;
        DROP TABLE IF EXISTS lists;
        DROP TABLE IF EXISTS tasks;
        DROP TABLE IF EXISTS household_settings;
        DROP TABLE IF EXISTS household_members;
        DROP INDEX IF EXISTS idx_documents_domain_visibility;
        ALTER TABLE documents DROP COLUMN IF EXISTS domain;
        ALTER TABLE documents DROP CONSTRAINT IF EXISTS documents_visibility_check;
        ALTER TABLE documents
            ADD CONSTRAINT documents_visibility_check
            CHECK (visibility IN ('household', 'private'));
        """
    )
