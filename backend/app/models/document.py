"""Uploaded document metadata model."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID, uuid4

from backend.app.db.base import Base
from sqlalchemy import DateTime, ForeignKey, Index, String, func
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.types import Uuid


class Document(Base):
    """Private storage metadata for a resume or other interview document."""

    __tablename__ = "documents"
    __table_args__ = (Index("ix_documents_user_document_type", "user_id", "document_type"),)

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    original_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    file_type: Mapped[str] = mapped_column(String(32), nullable=False)
    file_path: Mapped[str] = mapped_column(String(1024), nullable=False)
    document_type: Mapped[str] = mapped_column(String(32), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    user: Mapped[User] = relationship(back_populates="documents")
    interview_sessions: Mapped[list[InterviewSession]] = relationship(
        back_populates="document", passive_deletes=True
    )


from backend.app.models.interview_session import InterviewSession
from backend.app.models.user import User
