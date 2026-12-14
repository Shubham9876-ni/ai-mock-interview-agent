"""Generated interview question model with provenance fields."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import JSON, DateTime, ForeignKey, String, Text, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.types import Uuid

from backend.app.db.base import Base

JSONCompatible = JSON().with_variant(JSONB(), "postgresql")


class InterviewQuestion(Base):
    """A question in a session, with evidence retained as structured JSON."""

    __tablename__ = "interview_questions"
    __table_args__ = (
        UniqueConstraint("interview_id", "question_order", name="uq_question_session_order"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    interview_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("interview_sessions.id", ondelete="CASCADE"), nullable=False
    )
    question_text: Mapped[str] = mapped_column(Text, nullable=False)
    category: Mapped[str] = mapped_column(String(32), nullable=False)
    difficulty: Mapped[str] = mapped_column(String(16), nullable=False)
    supporting_evidence: Mapped[list[str]] = mapped_column(
        JSONCompatible, nullable=False, default=list
    )
    question_order: Mapped[int] = mapped_column(nullable=False)
    asked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    interview: Mapped[InterviewSession] = relationship(back_populates="questions")
    answers: Mapped[list[InterviewAnswer]] = relationship(
        back_populates="question", cascade="all, delete-orphan", passive_deletes=True
    )


from backend.app.models.interview_answer import InterviewAnswer
from backend.app.models.interview_session import InterviewSession
