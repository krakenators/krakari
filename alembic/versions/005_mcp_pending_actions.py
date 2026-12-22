"""MCP pending action confirmations table for mutating external tools.

Revision ID: 005_mcp_pending_actions
Revises: 004_circles_tasks_and_kitchen
Create Date: 2026-12-12
"""

from pathlib import Path

from alembic import op

revision = "005_mcp_pending_actions"
down_revision = "004_circles_tasks_and_kitchen"
branch_labels = None
depends_on = None

SQL_FILE = Path(__file__).resolve().parents[2] / "migrations" / "005_mcp_pending_actions.sql"


def upgrade() -> None:
    op.execute(SQL_FILE.read_text(encoding="utf-8"))


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS mcp_pending_actions;")
