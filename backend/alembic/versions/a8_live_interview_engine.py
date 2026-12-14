"""Persist A8 live interview progress and idempotent voice turns.

Revision ID: a8_live_interview_engine
Revises: a5_auth_interview_management
Create Date: 2026-12-14
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "a8_live_interview_engine"
down_revision: str | None = "a5_auth_interview_management"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("interview_sessions") as batch_op:
        batch_op.add_column(
            sa.Column("interview_stage", sa.String(32), nullable=False, server_default="introduction")
        )
        batch_op.add_column(sa.Column("current_question_id", postgresql.UUID(as_uuid=True), nullable=True))
        batch_op.add_column(
            sa.Column("current_followup_count", sa.Integer(), nullable=False, server_default="0")
        )
    with op.batch_alter_table("interview_questions") as batch_op:
        batch_op.add_column(sa.Column("asked_at", sa.DateTime(timezone=True), nullable=True))
    with op.batch_alter_table("interview_answers") as batch_op:
        batch_op.add_column(
            sa.Column("answer_stage", sa.String(32), nullable=False, server_default="introduction")
        )
        batch_op.add_column(sa.Column("turn_fingerprint", sa.String(64), nullable=True))
        batch_op.create_unique_constraint(
            "uq_interview_answers_turn_fingerprint", ["turn_fingerprint"]
        )


def downgrade() -> None:
    with op.batch_alter_table("interview_answers") as batch_op:
        batch_op.drop_constraint("uq_interview_answers_turn_fingerprint", type_="unique")
        batch_op.drop_column("turn_fingerprint")
        batch_op.drop_column("answer_stage")
    with op.batch_alter_table("interview_questions") as batch_op:
        batch_op.drop_column("asked_at")
    with op.batch_alter_table("interview_sessions") as batch_op:
        batch_op.drop_column("current_followup_count")
        batch_op.drop_column("current_question_id")
        batch_op.drop_column("interview_stage")
