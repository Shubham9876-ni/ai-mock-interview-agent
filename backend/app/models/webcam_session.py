"""Privacy-minimized webcam analytics for one interview monitoring session."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    JSON,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.types import Uuid

from backend.app.db.base import Base


class WebcamSession(Base):
    """Aggregated frame observations; no image or video data is stored."""

    __tablename__ = "webcam_sessions"
    __table_args__ = (
        UniqueConstraint("interview_id", name="uq_webcam_sessions_interview_id"),
        Index("ix_webcam_sessions_status", "status"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    interview_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("interview_sessions.id", ondelete="CASCADE"),
        nullable=False,
    )
    client_session_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="stopped", server_default="stopped")
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    monitoring_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    stopped_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_sample_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_face_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_head_direction: Mapped[str | None] = mapped_column(String(16), nullable=True)
    monitoring_seconds: Mapped[float] = mapped_column(Float, nullable=False, default=0.0, server_default="0")
    face_detected_seconds: Mapped[float] = mapped_column(Float, nullable=False, default=0.0, server_default="0")
    no_face_seconds: Mapped[float] = mapped_column(Float, nullable=False, default=0.0, server_default="0")
    multiple_face_event_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    multiple_face_event_timestamps: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    looking_away_seconds: Mapped[float] = mapped_column(Float, nullable=False, default=0.0, server_default="0")
    looking_away_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    away_candidate_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    away_cooldown_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    looking_away_intervals: Mapped[list[dict[str, object]]] = mapped_column(JSON, nullable=False, default=list)
    head_direction_counts: Mapped[dict[str, int]] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    interview: Mapped[InterviewSession] = relationship(back_populates="webcam_session")


from backend.app.models.interview_session import InterviewSession
