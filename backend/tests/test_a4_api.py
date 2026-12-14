"""A4 API tests with isolated SQLite persistence and mocked question generation."""

from collections.abc import Generator

import pymupdf as fitz
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.auth.jwt import create_access_token
from backend.app.auth.passwords import hash_password
from backend.app.core.config import Settings
from backend.app.db.base import Base
from backend.app.db.session import (
    SessionLocal,
    create_database_engine,
    get_db,
    get_optional_db,
)
from backend.app.main import create_app
from backend.app.models import InterviewQuestion as InterviewQuestionRecord
from backend.app.models import User
from backend.app.services import document_service
from backend.app.services.question_service import (
    QuestionGenerationFailure,
    QuestionProviderUnavailable,
    QuestionRateLimited,
)
from modules.question_generation import (
    EvidenceType,
    InterviewQuestion,
    QuestionCategory,
)

RESUME_TEXT = (
    "Ada Lovelace\nSKILLS\nPython\nPROJECTS\n"
    "Built a forecasting parser with Python.\nEDUCATION\nBSc Computer Science"
)
JOB_DESCRIPTION = (
    "Job Title: Data Engineer\nRequired Skills:\n- Python\n"
    "Responsibilities:\n- Build data pipelines"
)


@pytest.fixture
def client(tmp_path, monkeypatch: pytest.MonkeyPatch) -> Generator[TestClient, None, None]:
    """Provide an authenticated API client with isolated SQLite persistence."""
    from backend.app.api.routes import interviews

    monkeypatch.setattr(document_service, "UPLOADS_DIRECTORY", tmp_path / "uploads")
    engine = create_database_engine(f"sqlite:///{tmp_path / 'a4-api.db'}")
    Base.metadata.create_all(engine)

    with SessionLocal(bind=engine) as seed_session:
        user = User(
            name="A4 Test User",
            email="a4-api@example.com",
            hashed_password=hash_password("TestPassword123!"),
        )
        seed_session.add(user)
        seed_session.commit()
        seed_session.refresh(user)
        user_id = user.id

    def session_override() -> Generator[Session, None, None]:
        with SessionLocal(bind=engine) as request_session:
            yield request_session

    settings = Settings(_env_file=None, jwt_secret="a4-persistence-test-jwt-secret-long-enough")
    application = create_app(settings)
    application.dependency_overrides[get_db] = session_override
    application.dependency_overrides[get_optional_db] = session_override
    _token, _ = create_access_token(settings, user_id)
    monkeypatch.setattr(interviews, "generate_grounded_questions", lambda *args, **kwargs: _question_set())

    with TestClient(application) as test_client:
        login = test_client.post(
            "/api/auth/login",
            json={"email": "a4-api@example.com", "password": "TestPassword123!"},
        )
        assert login.status_code == 200
        test_client.headers.update(
            {"Authorization": f"Bearer {login.json()['access_token']}"}
        )
        yield test_client

    engine.dispose()


def _question_set() -> list[InterviewQuestion]:
    """Return controlled grounded output for route tests."""
    return [
        InterviewQuestion(
            question_id="Q01",
            question_text="What interests you about the Data Engineer role?",
            category=QuestionCategory.INTRODUCTION,
            difficulty="easy",
            generation_reason="Start with a short role-focused introduction.",
            expected_answer_focus="Relevant interests and background.",
            evidence_type=EvidenceType.INTRODUCTION,
        ),
        InterviewQuestion(
            question_id="Q02",
            question_text="You mentioned building a forecasting parser with Python. How did you validate its output?",
            category=QuestionCategory.RESUME_BASED,
            difficulty="medium",
            source_sections=["Projects"],
            supporting_resume_evidence=["Built a forecasting parser with Python."],
            generation_reason="Explore a named project from the resume.",
            expected_answer_focus="Validation approach and tradeoffs.",
            evidence_type=EvidenceType.RESUME,
        ),
    ]


def _pdf_bytes() -> bytes:
    document = fitz.open()
    page = document.new_page()
    page.insert_text((72, 72), RESUME_TEXT)
    content = document.tobytes()
    document.close()
    return content


def test_upload_endpoint_processes_txt_and_rejects_bad_uploads(client: TestClient) -> None:
    uploaded = client.post(
        "/api/documents/upload",
        files={"file": ("../resume.txt", RESUME_TEXT.encode(), "text/plain")},
    )
    assert uploaded.status_code == 201
    payload = uploaded.json()
    assert payload["original_filename"] == "resume.txt"
    assert payload["resume"]["sections"]["Skills"] == "Python"
    assert payload["document_id"] is not None

    unsupported = client.post(
        "/api/documents/upload", files={"file": ("resume.docx", b"bad", "application/octet-stream")}
    )
    empty = client.post("/api/documents/upload", files={"file": ("empty.txt", b"", "text/plain")})
    corrupt = client.post(
        "/api/documents/upload", files={"file": ("broken.pdf", b"bad", "application/pdf")}
    )
    assert unsupported.status_code == 415
    assert empty.status_code == 400
    assert corrupt.status_code == 400
    assert "filesystem" not in corrupt.text.lower()


def test_upload_endpoint_processes_pdf(client: TestClient) -> None:
    response = client.post(
        "/api/documents/upload",
        files={"file": ("resume.pdf", _pdf_bytes(), "application/pdf")},
    )
    assert response.status_code == 201
    assert response.json()["file_type"] == "pdf"
    assert "forecasting parser" in response.json()["resume"]["raw_text"]


def test_prepare_endpoint_builds_profile_from_resume_and_jd(client: TestClient) -> None:
    upload = client.post(
        "/api/documents/upload",
        files={"file": ("resume.txt", RESUME_TEXT.encode(), "text/plain")},
    ).json()
    response = client.post(
        "/api/interviews/prepare",
        json={"resume": upload["resume"], "job_description": JOB_DESCRIPTION},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["candidate_profile"]["candidate_name"] == "Ada Lovelace"
    assert payload["candidate_profile"]["skills"] == ["Python"]
    assert payload["candidate_profile"]["target_role"] == "Data Engineer"
    assert payload["interview_id"] is not None
    assert payload["job_description"]["required_skills"] == ["Python"]

    invalid = client.post(
        "/api/interviews/prepare",
        json={"resume": upload["resume"], "job_description": " "},
    )
    assert invalid.status_code == 422


def test_preparation_reload_reextracts_owned_resume_and_generation_uses_it(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Refresh recovery and generation use the source file attached to the session."""
    from backend.app.api.routes import interviews

    uploaded = client.post(
        "/api/documents/upload",
        files={"file": ("resume.txt", RESUME_TEXT.encode(), "text/plain")},
    ).json()
    prepared = client.post(
        "/api/interviews/prepare",
        json={
            "resume": uploaded["resume"],
            "job_description": JOB_DESCRIPTION,
            "document_id": uploaded["document_id"],
        },
    )
    assert prepared.status_code == 200
    interview_id = prepared.json()["interview_id"]

    reloaded = client.get(f"/api/interviews/{interview_id}/preparation")
    assert reloaded.status_code == 200
    assert reloaded.json()["candidate_profile"]["candidate_name"] == "Ada Lovelace"
    assert reloaded.json()["candidate_profile"]["skills"] == ["Python"]
    assert reloaded.json()["candidate_profile"]["target_role"] == "Data Engineer"

    received = {}

    def capture_generation(resume, profile, jd, **_kwargs):
        received.update(resume=resume, profile=profile, jd=jd)
        return _question_set()

    monkeypatch.setattr(interviews, "generate_grounded_questions", capture_generation)
    fabricated_resume = {
        "source_document": "resume.txt",
        "raw_text": "SKILLS\nFabricatedSkill\nPROJECTS\nFabricated project",
        "sections": {"Skills": "FabricatedSkill", "Projects": "Fabricated project"},
        "chunks": [],
    }
    generated = client.post(
        "/api/interviews/generate-questions",
        json={
            "resume": fabricated_resume,
            "job_description": JOB_DESCRIPTION,
            "interview_id": interview_id,
        },
    )

    assert generated.status_code == 200
    assert received["resume"].raw_text == RESUME_TEXT
    assert received["profile"].skills == ["Python"]
    assert "FabricatedSkill" not in received["resume"].raw_text


def test_question_endpoint_returns_evidence_and_maps_provider_failures(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from backend.app.api.routes import interviews

    monkeypatch.setattr(interviews, "generate_grounded_questions", lambda *args, **kwargs: _question_set())
    body = {
        "resume": {
            "source_document": "resume.txt",
            "raw_text": RESUME_TEXT,
            "sections": {
                "Personal Information": "Ada Lovelace",
                "Skills": "Python",
                "Projects": "Built a forecasting parser with Python.",
                "Education": "BSc Computer Science",
            },
            "chunks": [],
        },
        "job_description": JOB_DESCRIPTION,
    }
    response = client.post("/api/interviews/generate-questions", json=body)
    assert response.status_code == 200
    questions = response.json()["questions"]
    assert questions[1]["supporting_resume_evidence"] == [
        "Built a forecasting parser with Python."
    ]
    assert questions[1]["source_sections"] == ["Projects"]

    monkeypatch.setattr(
        interviews,
        "generate_grounded_questions",
        lambda *args, **kwargs: (_ for _ in ()).throw(QuestionRateLimited()),
    )
    assert client.post("/api/interviews/generate-questions", json=body).status_code == 429
    monkeypatch.setattr(
        interviews,
        "generate_grounded_questions",
        lambda *args, **kwargs: (_ for _ in ()).throw(QuestionProviderUnavailable()),
    )
    assert client.post("/api/interviews/generate-questions", json=body).status_code == 503
    monkeypatch.setattr(
        interviews,
        "generate_grounded_questions",
        lambda *args, **kwargs: (_ for _ in ()).throw(QuestionGenerationFailure()),
    )
    invalid_output = client.post("/api/interviews/generate-questions", json=body)
    assert invalid_output.status_code == 502
    assert "Groq" not in invalid_output.text
    assert "session is saved" not in invalid_output.json()["detail"]

    monkeypatch.setattr(
        interviews,
        "generate_grounded_questions",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            QuestionGenerationFailure(
                failure_stage="provider_request", provider_status=400
            )
        ),
    )
    rejected_request = client.post("/api/interviews/generate-questions", json=body)
    assert rejected_request.status_code == 502
    assert "HTTP 400" in rejected_request.json()["detail"]
    assert "session is saved" not in rejected_request.json()["detail"]


def test_failed_question_generation_preserves_session_for_safe_retry(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A session survives invalid output, and the same target accepts a clean retry."""
    from backend.app.api.routes import interviews

    resume = {
        "source_document": "resume-without-skills-heading.txt",
        "raw_text": "PROJECTS\nBuilt a forecasting parser with Python.",
        "sections": {"Projects": "Built a forecasting parser with Python."},
        "chunks": [
            {
                "section_name": "Projects",
                "chunk_text": "Built a forecasting parser with Python.",
                "source_document": "resume-without-skills-heading.txt",
                "chunk_index": 0,
            }
        ],
    }
    prepared = client.post(
        "/api/interviews/prepare",
        json={"resume": resume, "job_description": JOB_DESCRIPTION},
    )
    assert prepared.status_code == 200
    assert prepared.json()["candidate_profile"]["skills"] == []
    interview_id = prepared.json()["interview_id"]
    request = {
        "resume": resume,
        "job_description": JOB_DESCRIPTION,
        "interview_id": interview_id,
    }

    def invalid_generation(*_args, **_kwargs):
        raise QuestionGenerationFailure(failure_stage="grounding_validation")

    monkeypatch.setattr(interviews, "generate_grounded_questions", invalid_generation)
    failed = client.post("/api/interviews/generate-questions", json=request)
    assert failed.status_code == 502
    assert "Your interview session is saved" in failed.json()["detail"]
    assert "no questions were saved" in failed.json()["detail"].casefold()
    assert client.get(f"/api/interviews/{interview_id}").status_code == 200
    assert client.get(f"/api/interviews/{interview_id}/questions").json()["questions"] == []

    monkeypatch.setattr(interviews, "generate_grounded_questions", lambda *args, **kwargs: _question_set())
    retried = client.post("/api/interviews/generate-questions", json=request)
    assert retried.status_code == 200
    assert retried.json()["interview_id"] == interview_id
    assert len(retried.json()["questions"]) == 2
    assert len(client.get(f"/api/interviews/{interview_id}/questions").json()["questions"]) == 2


def test_database_persists_supported_document_session_and_questions(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Use only temporary SQLite rows and existing A3 tables for persistence."""
    from backend.app.api.routes import interviews

    monkeypatch.setattr(document_service, "UPLOADS_DIRECTORY", tmp_path / "uploads")
    engine = create_database_engine(f"sqlite:///{tmp_path / 'a4.db'}")
    Base.metadata.create_all(engine)
    with SessionLocal(bind=engine) as seed_session:
        user = User(name="Test User", email="a4@example.com", hashed_password="test-hash")
        seed_session.add(user)
        seed_session.commit()
        seed_session.refresh(user)
        user_id = user.id

    def session_override() -> Generator[Session, None, None]:
        with SessionLocal(bind=engine) as request_session:
            yield request_session

    settings = Settings(
        _env_file=None,
        jwt_secret="a4-persistence-test-jwt-secret-long-enough",
    )
    application = create_app(settings)
    application.dependency_overrides[get_db] = session_override
    application.dependency_overrides[get_optional_db] = session_override
    token, _ = create_access_token(settings, user_id)
    monkeypatch.setattr(interviews, "generate_grounded_questions", lambda *args, **kwargs: _question_set())

    try:
        with TestClient(application) as test_client:
            test_client.headers.update({"Authorization": f"Bearer {token}"})
            uploaded = test_client.post(
                "/api/documents/upload",
                files={"file": ("resume.txt", RESUME_TEXT.encode(), "text/plain")},
            )
            assert uploaded.status_code == 201
            document_id = uploaded.json()["document_id"]
            resume = uploaded.json()["resume"]

            prepared = test_client.post(
                "/api/interviews/prepare",
                json={
                    "resume": resume,
                    "job_description": JOB_DESCRIPTION,
                    "document_id": document_id,
                },
            )
            assert prepared.status_code == 200
            interview_id = prepared.json()["interview_id"]

            generated = test_client.post(
                "/api/interviews/generate-questions",
                json={
                    "resume": resume,
                    "job_description": JOB_DESCRIPTION,
                    "interview_id": interview_id,
                },
            )
            assert generated.status_code == 200
            assert generated.json()["interview_id"] == interview_id
            repeated = test_client.post(
                "/api/interviews/generate-questions",
                json={
                    "resume": resume,
                    "job_description": JOB_DESCRIPTION,
                    "interview_id": interview_id,
                },
            )
            assert repeated.status_code == 409

        with SessionLocal(bind=engine) as verify_session:
            saved_questions = verify_session.scalars(
                select(InterviewQuestionRecord).order_by(InterviewQuestionRecord.question_order)
            ).all()
            assert len(saved_questions) == 2
            assert saved_questions[1].supporting_evidence == [
                "Built a forecasting parser with Python."
            ]
    finally:
        application.dependency_overrides.clear()
        engine.dispose()
