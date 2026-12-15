"""A5 authentication, authorization, and interview lifecycle tests."""

from collections.abc import Generator
from datetime import UTC, datetime, timedelta, timezone
from uuid import UUID, uuid4

import jwt
import pytest
from backend.app.auth.passwords import hash_password
from backend.app.core.config import Settings
from backend.app.db.base import Base
from backend.app.db.session import SessionLocal, create_database_engine, get_db
from backend.app.main import create_app
from backend.app.models import Document, InterviewQuestion, InterviewSession, User
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

JWT_SECRET = "a5-test-secret-that-must-not-be-used-in-production"


@pytest.fixture
def auth_api(tmp_path):
    engine = create_database_engine(f"sqlite:///{tmp_path / 'a5.db'}")
    Base.metadata.create_all(engine)

    def session_override() -> Generator[Session, None, None]:
        with SessionLocal(bind=engine) as session:
            yield session

    settings = Settings(_env_file=None, jwt_secret=JWT_SECRET)
    application = create_app(settings)
    application.dependency_overrides[get_db] = session_override

    with TestClient(application) as client:
        yield client, engine, settings
    engine.dispose()


def _register(client: TestClient, email: str, name: str = "Test User"):
    response = client.post(
        "/api/auth/register",
        json={"name": name, "email": email, "password": "StrongPassword123!"},
    )
    assert response.status_code == 201
    return response.json()


def _login(client: TestClient, email: str, password: str = "StrongPassword123!"):
    response = client.post(
        "/api/auth/login",
        json={"email": email, "password": password},
    )
    return response


def test_registration_login_hash_and_current_user(auth_api):
    client, engine, _settings = auth_api
    profile = _register(client, "candidate@example.test")
    assert set(profile) == {"id", "name", "email", "created_at"}

    with SessionLocal(bind=engine) as session:
        user = session.scalar(select(User).where(User.email == "candidate@example.test"))
        assert user is not None
        assert user.hashed_password != "StrongPassword123!"
        assert user.hashed_password.startswith("$argon2")

    login = _login(client, "candidate@example.test")
    assert login.status_code == 200
    token = login.json()["access_token"]
    client.headers.update({"Authorization": f"Bearer {token}"})
    me = client.get("/api/auth/me")
    assert me.status_code == 200
    assert me.json()["email"] == "candidate@example.test"


def test_duplicate_incorrect_password_invalid_and_expired_jwt(auth_api):
    client, _engine, settings = auth_api
    _register(client, "duplicate@example.test")
    duplicate = client.post(
        "/api/auth/register",
        json={"name": "Duplicate", "email": "duplicate@example.test", "password": "StrongPassword123!"},
    )
    assert duplicate.status_code == 409

    wrong = _login(client, "duplicate@example.test", "WrongPassword123!")
    assert wrong.status_code == 401

    client.headers.update({"Authorization": "Bearer invalid.token.value"})
    assert client.get("/api/auth/me").status_code == 401

    expired = jwt.encode(
        {"sub": str(uuid4()), "iat": datetime.now(UTC) - timedelta(minutes=5), "exp": datetime.now(UTC) - timedelta(minutes=1)},
        JWT_SECRET,
        algorithm="HS256",
    )
    client.headers.update({"Authorization": f"Bearer {expired}"})
    assert client.get("/api/auth/me").status_code == 401


def test_unauthenticated_and_cross_user_access_rejected(auth_api):
    client, engine, settings = auth_api
    user_a = _register(client, "a@example.test")
    login_a = _login(client, "a@example.test")
    client.headers.update({"Authorization": f"Bearer {login_a.json()['access_token']}"})

    interview = client.post(
        "/api/interviews/",
        json={"target_role": "Backend Engineer", "job_description": "Build APIs"},
    )
    assert interview.status_code == 201
    interview_id = interview.json()["id"]

    with SessionLocal(bind=engine) as session:
        user_b = User(name="User B", email="b@example.test", hashed_password=hash_password("StrongPassword123!"))
        session.add(user_b)
        session.commit()
        user_b_id = user_b.id

    login_b = _login(client, "b@example.test")
    if login_b.status_code == 200:
        client.headers.update({"Authorization": f"Bearer {login_b.json()['access_token']}"})
    else:
        login_b = client.post("/api/auth/login", json={"email": "b@example.test", "password": "StrongPassword123!"})
        client.headers.update({"Authorization": f"Bearer {login_b.json()['access_token']}"})

    assert client.get(f"/api/interviews/{interview_id}").status_code == 404
    assert client.get(f"/api/interviews/{interview_id}/questions").status_code == 404

    fake_document_id = str(uuid4())
    assert client.post("/api/documents/upload", data={"user_id": user_a["id"]}, files={"file": ("resume.txt", b"Resume", "text/plain")}).status_code == 201

    client.headers.pop("Authorization", None)
    assert client.get("/api/auth/me").status_code == 401
    assert client.get("/api/interviews/").status_code == 401


def test_interview_lifecycle_pagination_questions_and_delete(auth_api):
    client, engine, _settings = auth_api
    _register(client, "lifecycle@example.test")
    login = _login(client, "lifecycle@example.test")
    client.headers.update({"Authorization": f"Bearer {login.json()['access_token']}"})

    created = client.post(
        "/api/interviews/",
        json={"target_role": "Data Engineer", "job_description": "Build data pipelines"},
    )
    assert created.status_code == 201
    interview_id = created.json()["id"]

    listed = client.get("/api/interviews/?skip=0&limit=10")
    assert listed.status_code == 200
    assert [item["id"] for item in listed.json()] == [interview_id]

    in_progress = client.patch(f"/api/interviews/{interview_id}/status", json={"status": "in_progress"})
    assert in_progress.status_code == 200
    assert in_progress.json()["started_at"] is not None

    invalid = client.patch(f"/api/interviews/{interview_id}/status", json={"status": "created"})
    assert invalid.status_code == 409

    completed = client.patch(f"/api/interviews/{interview_id}/status", json={"status": "completed"})
    assert completed.status_code == 200
    assert completed.json()["completed_at"] is not None

    with SessionLocal(bind=engine) as session:
        interview = session.get(InterviewSession, UUID(interview_id))
        session.add(
            InterviewQuestion(
                interview_id=interview.id,
                question_text="Explain a Python pipeline.",
                category="technical",
                difficulty="medium",
                supporting_evidence=["Python"],
                question_order=1,
            )
        )
        session.commit()

    questions = client.get(f"/api/interviews/{interview_id}/questions")
    assert questions.status_code == 200
    assert questions.json()["questions"][0]["question_order"] == 1

    deleted = client.delete(f"/api/interviews/{interview_id}")
    assert deleted.status_code == 204
    assert client.get(f"/api/interviews/{interview_id}").status_code == 404


def test_resume_upload_in_tests_goes_to_a_temporary_folder(auth_api, isolated_uploads_directory) -> None:
    from backend.app.services import document_service

    real_uploads = document_service.PROJECT_ROOT / "uploads"
    client, _engine, _settings = auth_api
    real_before = sorted(path.name for path in real_uploads.glob("*"))
    _register(client, "uploader@example.test")
    token = _login(client, "uploader@example.test").json()["access_token"]
    client.headers.update({"Authorization": f"Bearer {token}"})

    uploaded = client.post(
        "/api/documents/upload", files={"file": ("resume.txt", b"Resume", "text/plain")}
    )

    assert uploaded.status_code == 201
    assert document_service.UPLOADS_DIRECTORY == isolated_uploads_directory
    assert [path.suffix for path in isolated_uploads_directory.iterdir()] == [".txt"]
    assert sorted(path.name for path in real_uploads.glob("*")) == real_before
