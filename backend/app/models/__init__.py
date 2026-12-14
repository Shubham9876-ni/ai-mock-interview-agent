"""Central ORM model registry imported by Alembic autogeneration."""

from backend.app.models.document import Document
from backend.app.models.evaluation_report import EvaluationReport
from backend.app.models.interview_answer import InterviewAnswer
from backend.app.models.interview_question import InterviewQuestion
from backend.app.models.interview_session import InterviewSession
from backend.app.models.user import User
from backend.app.models.webcam_session import WebcamSession

__all__ = [
    "Document",
    "EvaluationReport",
    "InterviewAnswer",
    "InterviewQuestion",
    "InterviewSession",
    "User",
    "WebcamSession",
]
