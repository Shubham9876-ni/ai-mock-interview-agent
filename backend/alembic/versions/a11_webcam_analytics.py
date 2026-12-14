"""Persist privacy-minimized webcam analytics for interview sessions.

Revision ID: a11_webcam_analytics
Revises: a8_live_interview_engine
Create Date: 2026-12-14
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "a11_webcam_analytics"
down_revision: str | None = "a8_live_interview_engine"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "webcam_sessions",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("interview_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("client_session_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("status", sa.String(length=16), server_default="stopped", nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("monitoring_started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("stopped_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_sample_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_face_count", sa.Integer(), nullable=True),
        sa.Column("last_head_direction", sa.String(length=16), nullable=True),
        sa.Column("monitoring_seconds", sa.Float(), server_default="0", nullable=False),
        sa.Column("face_detected_seconds", sa.Float(), server_default="0", nullable=False),
        sa.Column("no_face_seconds", sa.Float(), server_default="0", nullable=False),
        sa.Column("multiple_face_event_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("multiple_face_event_timestamps", sa.JSON(), nullable=False),
        sa.Column("looking_away_seconds", sa.Float(), server_default="0", nullable=False),
        sa.Column("looking_away_started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("away_candidate_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("away_cooldown_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("looking_away_intervals", sa.JSON(), nullable=False),
        sa.Column("head_direction_counts", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(
            ["interview_id"], ["interview_sessions.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("interview_id", name="uq_webcam_sessions_interview_id"),
    )
    op.create_index("ix_webcam_sessions_status", "webcam_sessions", ["status"])


def downgrade() -> None:
    op.drop_index("ix_webcam_sessions_status", table_name="webcam_sessions")
    op.drop_table("webcam_sessions")
