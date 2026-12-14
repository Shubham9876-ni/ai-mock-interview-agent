"""Interview lifecycle and session model."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.types import Uuid

from backend.app.db.base import Base


class InterviewSession(Base):
    """An interview associated with one user and optionally one document."""

    __tablename__ = "interview_sessions"
    __table_args__ = (
        CheckConstraint(
            "interview_status IN ('created', 'in_progress', 'completed', 'cancelled')",
            name="allowed_interview_status",
        ),
        Index("ix_interview_sessions_user_id", "user_id"),
        Index("ix_interview_sessions_status", "interview_status"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    document_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("documents.id", ondelete="SET NULL"), nullable=True
    )
    job_description: Mapped[str] = mapped_column(Text, nullable=False)
    target_role: Mapped[str | None] = mapped_column(String(200), nullable=True)
    interview_status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="created", server_default="created"
    )
    interview_stage: Mapped[str] = mapped_column(
        String(32), nullable=False, default="introduction", server_default="introduction"
    )
    current_question_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    current_followup_count: Mapped[int] = mapped_column(nullable=False, default=0, server_default="0")
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    user: Mapped[User] = relationship(back_populates="interviews")
    document: Mapped[Document | None] = relationship(back_populates="interview_sessions")
    questions: Mapped[list[InterviewQuestion]] = relationship(
        back_populates="interview", cascade="all, delete-orphan", passive_deletes=True
    )
    answers: Mapped[list[InterviewAnswer]] = relationship(
        back_populates="interview", cascade="all, delete-orphan", passive_deletes=True
    )
    evaluation_report: Mapped[EvaluationReport | None] = relationship(
        back_populates="interview",
        cascade="all, delete-orphan",
        passive_deletes=True,
        uselist=False,
    )
    webcam_session: Mapped[WebcamSession | None] = relationship(
        back_populates="interview", cascade="all, delete-orphan", passive_deletes=True, uselist=False
    )


from backend.app.models.document import Document
from backend.app.models.evaluation_report import EvaluationReport
from backend.app.models.interview_answer import InterviewAnswer
from backend.app.models.interview_question import InterviewQuestion
from backend.app.models.user import User
from backend.app.models.webcam_session import WebcamSession
