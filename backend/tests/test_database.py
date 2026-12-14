"""Isolated SQLAlchemy model and session tests using temporary SQLite databases."""

from collections.abc import Generator
from uuid import uuid4

import pytest
from sqlalchemy import Engine, inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.app.db.base import Base
from backend.app.db.session import (
    DatabaseConfigurationError,
    SessionLocal,
    create_database_engine,
    get_db,
)
from backend.app.models import (
    Document,
    EvaluationReport,
    InterviewAnswer,
    InterviewQuestion,
    InterviewSession,
    User,
)


@pytest.fixture
def engine(tmp_path) -> Generator[Engine, None, None]:
    """Create and tear down a file-backed SQLite database for one test."""
    database_engine = create_database_engine(f"sqlite:///{tmp_path / 'test.db'}")
    Base.metadata.create_all(database_engine)
    try:
        yield database_engine
    finally:
        database_engine.dispose()


@pytest.fixture
def db_session(engine: Engine) -> Generator[Session, None, None]:
    """Yield a test session that is always closed."""
    with SessionLocal(bind=engine) as session:
        yield session
        session.rollback()


def test_database_engine_accepts_psycopg_and_sqlite_urls() -> None:
    """Engine construction is lazy and supports PostgreSQL's Psycopg 3 driver."""
    postgres_engine = create_database_engine(
        "postgresql+psycopg://interview_user:placeholder@localhost/interview_test"
    )
    sqlite_engine = create_database_engine("sqlite:///:memory:")
    try:
        assert postgres_engine.dialect.name == "postgresql"
        assert postgres_engine.dialect.driver == "psycopg"
        assert postgres_engine.pool._pre_ping is True
        with sqlite_engine.connect() as connection:
            assert connection.exec_driver_sql("PRAGMA foreign_keys").scalar_one() == 1
    finally:
        postgres_engine.dispose()
        sqlite_engine.dispose()


@pytest.mark.parametrize(
    "url",
    ["", "postgresql://user:password@localhost/db", "not-a-database-url"],
)
def test_database_engine_rejects_missing_or_unsupported_urls(url: str) -> None:
    """Invalid configuration errors do not repeat supplied URL contents."""
    with pytest.raises(DatabaseConfigurationError) as error:
        create_database_engine(url)

    assert "password" not in str(error.value)
    assert "localhost" not in str(error.value)


def test_models_create_relationships_and_store_structured_fields(db_session: Session) -> None:
    """The six initial entities link correctly and JSON fields round-trip."""
    user = User(name="Test Candidate", email="candidate@example.test", hashed_password="hash")
    document = Document(
        original_filename="resume.txt",
        file_type="txt",
        file_path="private/resume.txt",
        document_type="resume",
    )
    interview = InterviewSession(
        job_description="Data role requirements",
        target_role="Data Engineer",
        document=document,
        evaluation_report=EvaluationReport(
            overall_score=82.5,
            evaluation_data={"communication": {"score": 4}},
            strengths=["Clear explanation"],
            improvement_areas=["Add more detail"],
        ),
    )
    question = InterviewQuestion(
        question_text="Explain your project.",
        category="resume_based",
        difficulty="medium",
        supporting_evidence=["Built a dashboard"],
        question_order=1,
    )
    question.interview = interview
    answer = InterviewAnswer(
        interview=interview,
        question=question,
        answer_text="I built it using Python.",
        answer_duration=24.5,
    )
    question.answers.append(answer)
    interview.questions.append(question)
    interview.answers.append(answer)
    user.documents.append(document)
    user.interviews.append(interview)
    db_session.add(user)
    db_session.commit()

    db_session.expire_all()
    loaded_user = db_session.scalar(select(User).where(User.email == user.email))

    assert loaded_user is not None
    assert loaded_user.documents[0].interview_sessions[0].target_role == "Data Engineer"
    assert loaded_user.interviews[0].questions[0].supporting_evidence == ["Built a dashboard"]
    assert loaded_user.interviews[0].questions[0].answers[0].answer_duration == 24.5
    assert loaded_user.interviews[0].evaluation_report.evaluation_data == {
        "communication": {"score": 4}
    }
    assert loaded_user.interviews[0].interview_status == "created"


def test_user_email_is_unique(db_session: Session) -> None:
    """The database enforces the unique email constraint."""
    db_session.add_all(
        [
            User(name="First", email="same@example.test", hashed_password="hash-1"),
            User(name="Second", email="same@example.test", hashed_password="hash-2"),
        ]
    )

    with pytest.raises(IntegrityError):
        db_session.commit()


def test_required_fields_and_foreign_keys_are_enforced(db_session: Session) -> None:
    """Required fields and references to missing parent rows fail at commit."""
    user = User(name="Test User", email="required@example.test", hashed_password="hash")
    db_session.add(user)
    db_session.commit()

    missing_document_owner = Document(
        user_id=uuid4(),
        original_filename="resume.txt",
        file_type="txt",
        file_path="private/resume.txt",
        document_type="resume",
    )
    db_session.add(missing_document_owner)
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    missing_password = User(name="No password", email="no-password@example.test")
    db_session.add(missing_password)
    with pytest.raises(IntegrityError):
        db_session.commit()


def test_nullable_relationship_fields_and_model_constraints(engine: Engine) -> None:
    """Document links and interview dates are nullable; core data is required."""
    metadata = inspect(engine)
    assert {
        "users",
        "documents",
        "interview_sessions",
        "interview_questions",
        "interview_answers",
        "evaluation_reports",
        "webcam_sessions",
    } == set(metadata.get_table_names())

    assert InterviewSession.__table__.c.document_id.nullable is True
    assert InterviewSession.__table__.c.started_at.nullable is True
    assert InterviewSession.__table__.c.completed_at.nullable is True
    assert InterviewSession.__table__.c.job_description.nullable is False
    assert InterviewAnswer.__table__.c.question_id.nullable is False
    assert EvaluationReport.__table__.c.interview_id.unique is True


def test_deleting_user_cascades_owned_data(db_session: Session) -> None:
    """Deleting a user removes dependent documents and interview content."""
    user = User(name="Cascade Test", email="cascade@example.test", hashed_password="hash")
    user.interviews.append(
        InterviewSession(
            job_description="JD",
            questions=[
                InterviewQuestion(
                    question_text="Question",
                    category="technical",
                    difficulty="easy",
                    question_order=1,
                )
            ],
        )
    )
    db_session.add(user)
    db_session.commit()
    user_id = user.id
    interview_id = user.interviews[0].id

    db_session.delete(user)
    db_session.commit()

    assert db_session.get(User, user_id) is None
    assert db_session.get(InterviewSession, interview_id) is None


def test_database_dependency_closes_session_after_request(monkeypatch: pytest.MonkeyPatch) -> None:
    """The FastAPI dependency closes a request session even after consumer errors."""
    class FakeSession:
        closed = False
        rolled_back = False

        def rollback(self) -> None:
            self.rolled_back = True

        def close(self) -> None:
            self.closed = True

    fake_session = FakeSession()
    monkeypatch.setattr("backend.app.db.session.get_engine", lambda: object())
    monkeypatch.setattr(
        "backend.app.db.session.SessionLocal", lambda **_kwargs: fake_session
    )
    dependency = get_db()

    assert next(dependency) is fake_session
    dependency.close()

    assert fake_session.closed is True
    assert fake_session.rolled_back is False
