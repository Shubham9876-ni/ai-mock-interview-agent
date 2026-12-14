"""Candidate interview answer model."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.types import Uuid

from backend.app.db.base import Base


class InterviewAnswer(Base):
    """A candidate response linked to its session and question."""

    __tablename__ = "interview_answers"
    __table_args__ = (
        CheckConstraint("answer_duration >= 0", name="nonnegative_answer_duration"),
        Index("ix_interview_answers_interview_id", "interview_id"),
        Index("ix_interview_answers_question_id", "question_id"),
        UniqueConstraint("turn_fingerprint", name="uq_interview_answers_turn_fingerprint"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    interview_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("interview_sessions.id", ondelete="CASCADE"), nullable=False
    )
    question_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("interview_questions.id", ondelete="CASCADE"), nullable=False
    )
    answer_text: Mapped[str] = mapped_column(Text, nullable=False)
    answer_stage: Mapped[str] = mapped_column(
        String(32), nullable=False, default="introduction", server_default="introduction"
    )
    turn_fingerprint: Mapped[str | None] = mapped_column(String(64), nullable=True)
    answer_duration: Mapped[float | None] = mapped_column(nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    interview: Mapped[InterviewSession] = relationship(back_populates="answers")
    question: Mapped[InterviewQuestion] = relationship(back_populates="answers")


from backend.app.models.interview_question import InterviewQuestion
from backend.app.models.interview_session import InterviewSession
