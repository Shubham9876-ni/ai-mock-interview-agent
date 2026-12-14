"""A5 authentication and interview lifecycle support.

Revision ID: a5_auth_interview_management
Revises: 4c01d053913e
Create Date: 2026-12-11
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a5_auth_interview_management"
down_revision: str | None = "4c01d053913e"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("UPDATE interview_sessions SET interview_status = 'created' WHERE interview_status = 'draft'")

    with op.batch_alter_table("interview_sessions") as batch_op:
        batch_op.add_column(
            sa.Column(
                "updated_at",
                sa.DateTime(timezone=True),
                server_default=sa.text("(CURRENT_TIMESTAMP)"),
                nullable=False,
            )
        )
        batch_op.alter_column(
            "interview_status",
            existing_type=sa.String(length=32),
            server_default="created",
            existing_nullable=False,
        )
        batch_op.create_check_constraint(
            "allowed_interview_status",
            "interview_status IN ('created', 'in_progress', 'completed', 'cancelled')",
        )


def downgrade() -> None:
    with op.batch_alter_table("interview_sessions") as batch_op:
        batch_op.drop_constraint("allowed_interview_status", type_="check")
        batch_op.alter_column(
            "interview_status",
            existing_type=sa.String(length=32),
            server_default="draft",
            existing_nullable=False,
        )
        batch_op.drop_column("updated_at")

    op.execute("UPDATE interview_sessions SET interview_status = 'draft' WHERE interview_status = 'created'")
