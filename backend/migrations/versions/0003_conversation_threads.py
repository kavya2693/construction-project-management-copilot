"""follow-up questions: investigations form threads

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-17
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("investigations", sa.Column("parent_id", sa.String(32), nullable=True))
    op.add_column("investigations", sa.Column("thread_id", sa.String(32), nullable=True))
    op.create_index("ix_investigations_thread_id", "investigations", ["thread_id"])


def downgrade() -> None:
    op.drop_index("ix_investigations_thread_id", "investigations")
    op.drop_column("investigations", "thread_id")
    op.drop_column("investigations", "parent_id")
