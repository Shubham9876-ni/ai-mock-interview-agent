"""Structured interview evaluation report model."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID, uuid4

from backend.app.db.base import Base
from sqlalchemy import JSON, DateTime, Float, ForeignKey, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.types import Uuid

JSONCompatible = JSON().with_variant(JSONB(), "postgresql")


class EvaluationReport(Base):
    """One evaluation report per interview, retaining structured feedback."""

    __tablename__ = "evaluation_reports"

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    interview_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("interview_sessions.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    overall_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    evaluation_data: Mapped[dict[str, object]] = mapped_column(
        JSONCompatible, nullable=False, default=dict
    )
    strengths: Mapped[list[str]] = mapped_column(JSONCompatible, nullable=False, default=list)
    improvement_areas: Mapped[list[str]] = mapped_column(
        JSONCompatible, nullable=False, default=list
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    interview: Mapped[InterviewSession] = relationship(back_populates="evaluation_report")


from backend.app.models.interview_session import InterviewSession
