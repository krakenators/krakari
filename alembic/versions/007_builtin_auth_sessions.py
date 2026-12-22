"""Add built-in auth password hashes on household_members and user_sessions table.

Revision ID: 007_builtin_auth_sessions
Revises: 006_modularity_indexes_and_scoping
Create Date: 2026-12-13
"""

from pathlib import Path

from alembic import op

revision = "007_builtin_auth_sessions"
down_revision = "006_modularity_and_scoping"
branch_labels = None
depends_on = None

SQL_FILE = Path(__file__).resolve().parents[2] / "migrations" / "007_builtin_auth_sessions.sql"


def upgrade() -> None:
    op.execute(SQL_FILE.read_text(encoding="utf-8"))


def downgrade() -> None:
    op.execute(
        """
        DROP TABLE IF EXISTS user_sessions;
        ALTER TABLE household_members DROP COLUMN IF EXISTS password_hash;
        """
    )
