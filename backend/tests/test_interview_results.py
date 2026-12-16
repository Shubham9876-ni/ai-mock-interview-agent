"""Answer evaluation API tests with isolated SQLite and mocked Groq responses."""

from __future__ import annotations

import json
from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from backend.app.core.config import Settings
from backend.app.db.base import Base
from backend.app.db.session import SessionLocal, create_database_engine, get_db
from backend.app.main import create_app
from backend.app.models import (
    Document,
    EvaluationReport,
    InterviewAnswer,
    InterviewQuestion,
    InterviewSession,
)
from modules.document_ingestion import ResumeIngestion

JWT_SECRET = "isolated-test-secret-with-adequate-length-987654321"
ANSWER_TEXT = "I built a Python API using FastAPI for a class project; um, we added tests."


def _make_client(tmp_path, *, groq_api_key: str | None = "test-groq-key"):
    engine = create_database_engine(f"sqlite:///{tmp_path / 'results.db'}")
    Base.metadata.create_all(engine)

    def session_override() -> Generator[Session, None, None]:
        with SessionLocal(bind=engine) as session:
            yield session

    settings = Settings(
        _env_file=None,
        jwt_secret=JWT_SECRET,
        groq_api_key=groq_api_key,
    )
    application = create_app(settings)
    application.dependency_overrides[get_db] = session_override
    return engine, TestClient(application)


def _register_and_login(client: TestClient, email: str) -> None:
    registered = client.post(
        "/api/auth/register",
        json={"name": "Test Candidate", "email": email, "password": "StrongPassword123!"},
    )
    assert registered.status_code == 201
    login = client.post(
        "/api/auth/login", json={"email": email, "password": "StrongPassword123!"}
    )
    assert login.status_code == 200
    client.headers["Authorization"] = f"Bearer {login.json()['access_token']}"


def _make_completed_interview(client: TestClient, engine, *, add_answer: bool = True) -> tuple[str, str | None]:
    created = client.post(
        "/api/interviews/",
        json={"target_role": "Backend Engineer", "job_description": "Build reliable APIs."},
    )
    assert created.status_code == 201
    interview_id = created.json()["id"]
    answer_id = None
    assert client.patch(
        f"/api/interviews/{interview_id}/status", json={"status": "in_progress"}
    ).status_code == 200

    if add_answer:
        with SessionLocal(bind=engine) as session:
            question = InterviewQuestion(
                interview_id=UUID(interview_id),
                question_text="Describe an API you built.",
                category="project",
                difficulty="medium",
                supporting_evidence=["Resume lists an API project"],
                question_order=1,
            )
            session.add(question)
            session.commit()
            question_id = str(question.id)

        saved = client.post(
            f"/api/interviews/{interview_id}/answers",
            json={
                "question_id": question_id,
                "answer_text": ANSWER_TEXT,
                "answer_duration": 45,
            },
        )
        assert saved.status_code == 201
        answer_id = saved.json()["id"]

    assert client.patch(
        f"/api/interviews/{interview_id}/status", json={"status": "completed"}
    ).status_code == 200
    return interview_id, answer_id


def _fake_groq(
    counter: dict[str, int],
    *,
    invalid_evidence: bool = False,
    invalid_structured_response: bool = False,
    constructor_args: dict[str, object] | None = None,
    request_args: dict[str, object] | None = None,
    scores_by_category: dict[str, int] | None = None,
):
    class FakeGroq:
        def __init__(self, **kwargs) -> None:
            if constructor_args is not None:
                constructor_args.update(kwargs)
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

        def create(self, **_kwargs):
            counter["calls"] += 1
            if request_args is not None:
                request_args.update(_kwargs)
            supplied = json.loads(_kwargs["messages"][1]["content"])
            answer_evaluations = []
            for item in supplied:
                score = (scores_by_category or {}).get(item["question_category"])
                criteria = (
                    {
                        "relevance": score,
                        "technical_accuracy": score,
                        "clarity_and_structure": score,
                        "specificity_and_examples": score,
                        "communication_quality": score,
                    }
                    if score is not None
                    else {
                        "relevance": 90,
                        "technical_accuracy": 80,
                        "clarity_and_structure": 70,
                        "specificity_and_examples": 60,
                        "communication_quality": 100,
                    }
                )
                answer_evaluations.append(
                    {
                        "question_id": item["question_id"],
                        "criteria": criteria,
                        "explanation": "The answer gives a concrete API example.",
                        "strengths": ["Names the project technology"],
                        "improvement_areas": ["Explain the result in more detail"],
                        "evidence_quotes": [
                            "unsupported quote"
                            if invalid_evidence
                            else next(
                                (
                                    phrase
                                    for phrase in ("I built a Python API", "We used Java", "Flutter")
                                    if any(
                                        phrase in segment["saved_candidate_transcript"]
                                        for segment in item["answer_segments"]
                                    )
                                ),
                                item["answer_segments"][0]["saved_candidate_transcript"],
                            )
                        ],
                    }
                )
            payload = {
                "answer_evaluations": answer_evaluations,
                "interview_summary": "The candidate described a class project API.",
                "strengths": [
                    {"text": "Gives a relevant project example", "answer_ids": [supplied[0]["answer_segments"][0]["answer_id"]]}
                ],
                "improvement_areas": [
                    {"text": "Add more detail about outcomes", "answer_ids": [supplied[0]["answer_segments"][0]["answer_id"]]}
                ],
                "recommendations": [
                    {
                        "text": "Practice explaining project outcomes with specific measures.",
                        "answer_ids": [supplied[0]["answer_segments"][0]["answer_id"]],
                    }
                ],
            }
            content = json.dumps({"answer_evaluations": []}) if invalid_structured_response else json.dumps(payload)
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))])

    return FakeGroq


def test_evaluation_persists_rubric_report_and_is_idempotent(tmp_path, monkeypatch) -> None:
    """Scores use one rubric, transcript evidence is checked, and repeats reuse the report."""
    engine, client = _make_client(tmp_path)
    counter = {"calls": 0}
    constructor_args: dict[str, object] = {}
    request_args: dict[str, object] = {}
    monkeypatch.setattr(
        "groq.Groq",
        _fake_groq(counter, constructor_args=constructor_args, request_args=request_args),
    )

    with client:
        _register_and_login(client, "results@example.test")
        interview_id, answer_id = _make_completed_interview(client, engine)

        response = client.post(f"/api/interviews/{interview_id}/evaluation")
        assert response.status_code == 200
        assert constructor_args["base_url"] == "https://api.groq.com"
        assert request_args["max_completion_tokens"] == 16_384
        assert request_args["reasoning_effort"] == "low"
        report = response.json()
        assert report["overall_score"] == 80
        assert report["evaluation_data"]["rubric_version"] == "a9-v2"
        assert report["evaluation_data"]["candidate"]["name"] == "Test Candidate"
        assert report["evaluation_data"]["interview"]["target_role"] == "Backend Engineer"

        answer_eval = report["evaluation_data"]["answer_evaluations"][0]
        assert answer_eval["answer_ids"] == [answer_id]
        assert answer_eval["criterion_scores"]["technical_accuracy"] == 80
        assert answer_eval["evidence_quotes"] == ["I built a Python API"]
        assert answer_eval["evidence_sources"] == [{"answer_id": answer_id, "quote": "I built a Python API"}]
        assert report["evaluation_data"]["category_scores"][0]["category"] == "project"
        assert report["evaluation_data"]["category_scores"][0]["question_count"] == 1
        assert report["evaluation_data"]["interview"]["evaluated_question_count"] == 1
        speech = report["evaluation_data"]["speech_analysis"]
        assert speech["words_per_minute"]["status"] == "estimate"
        assert speech["filler_words"]["count"] == 1
        assert speech["long_pauses"]["status"] == "unavailable"
        assert len(report["evaluation_data"]["recommendations"]) == 1
        assert "does not make hiring decisions" in report["evaluation_data"]["decision_scope"]

        repeated = client.post(f"/api/interviews/{interview_id}/evaluation")
        fetched = client.get(f"/api/interviews/{interview_id}/evaluation")
        assert repeated.status_code == fetched.status_code == 200
        assert repeated.json()["id"] == report["id"] == fetched.json()["id"]
        assert counter["calls"] == 1

    engine.dispose()


def test_turns_are_aggregated_once_per_question_and_scores_are_question_weighted(
    tmp_path, monkeypatch
) -> None:
    engine, client = _make_client(tmp_path)
    request_args: dict[str, object] = {}
    monkeypatch.setattr(
        "groq.Groq",
        _fake_groq(
            {"calls": 0},
            request_args=request_args,
            scores_by_category={"project": 100, "technical": 0},
        ),
    )
    with client:
        _register_and_login(client, "grouped@example.test")
        interview_id, _ = _make_completed_interview(client, engine)
        with SessionLocal(bind=engine) as session:
            interview = session.get(InterviewSession, UUID(interview_id))
            original_question = session.scalar(
                select(InterviewQuestion).where(InterviewQuestion.interview_id == UUID(interview_id))
            )
            assert interview is not None and original_question is not None
            first_answer = session.scalar(
                select(InterviewAnswer).where(InterviewAnswer.question_id == original_question.id)
            )
            assert first_answer is not None
            base_time = datetime.now(UTC)
            first_answer.created_at = base_time
            session.add_all(
                [
                    InterviewAnswer(
                        interview_id=interview.id,
                        question_id=original_question.id,
                        answer_text="We used Java for the backend.",
                        answer_stage="introduction",
                        created_at=base_time + timedelta(seconds=1),
                    ),
                    InterviewAnswer(
                        interview_id=interview.id,
                        question_id=original_question.id,
                        answer_text="Flutter renders the mobile interface.",
                        answer_stage="introduction",
                        created_at=base_time + timedelta(seconds=2),
                    ),
                ]
            )
            second_question = InterviewQuestion(
                interview_id=interview.id,
                question_text="Explain one technical concept.",
                category="technical",
                difficulty="medium",
                supporting_evidence=[],
                question_order=2,
            )
            session.add(second_question)
            session.flush()
            session.add(
                InterviewAnswer(
                    interview_id=interview.id,
                    question_id=second_question.id,
                    answer_text="Flutter renders mobile interfaces.",
                    answer_stage="technical_job_related",
                    created_at=base_time + timedelta(seconds=3),
                )
            )
            session.commit()
            first_question_id = str(original_question.id)
            second_question_id = str(second_question.id)

        response = client.post(f"/api/interviews/{interview_id}/evaluation")
        assert response.status_code == 200, response.text
        report = response.json()
        evaluations = report["evaluation_data"]["answer_evaluations"]
        assert [item["question_id"] for item in evaluations] == [
            first_question_id,
            second_question_id,
        ]
        assert len(evaluations) == 2
        assert len(evaluations[0]["answer_ids"]) == 3
        assert [segment["saved_candidate_transcript"] for segment in json.loads(
            request_args["messages"][1]["content"]
        )[0]["answer_segments"]] == [
            ANSWER_TEXT,
            "We used Java for the backend.",
            "Flutter renders the mobile interface.",
        ]
        assert evaluations[0]["evidence_sources"][0]["answer_id"] == evaluations[0]["answer_ids"][0]
        assert report["overall_score"] == 50
        assert report["evaluation_data"]["interview"]["evaluated_question_count"] == 2
        assert report["evaluation_data"]["category_scores"][0]["question_count"] == 1

    engine.dispose()


def test_report_metadata_uses_resume_name_and_role_parsed_from_jd(tmp_path, monkeypatch) -> None:
    engine, client = _make_client(tmp_path)
    monkeypatch.setattr("groq.Groq", _fake_groq({"calls": 0}))
    resume = ResumeIngestion(
        source_document="resume.txt",
        raw_text="Ada Lovelace",
        sections={"Personal Information": "Ada Lovelace"},
        chunks=[],
    )
    monkeypatch.setattr(
        "backend.app.services.evaluation_service.load_stored_resume",
        lambda _document: resume,
    )
    with client:
        _register_and_login(client, "metadata@example.test")
        interview_id, _ = _make_completed_interview(client, engine)
        with SessionLocal(bind=engine) as session:
            interview = session.get(InterviewSession, UUID(interview_id))
            assert interview is not None
            interview.user.name = "nil"
            interview.job_description = (
                "Machine Learning (ML) Engineer will build model-serving systems."
            )
            document = Document(
                user_id=interview.user_id,
                original_filename="resume.txt",
                file_type="txt",
                file_path="missing-test-file.txt",
                document_type="resume",
            )
            session.add(document)
            session.flush()
            interview.document_id = document.id
            interview.target_role = None
            session.commit()

        report = client.post(f"/api/interviews/{interview_id}/evaluation")
        assert report.status_code == 200, report.text
        metadata = report.json()["evaluation_data"]
        assert metadata["candidate"]["name"] == "Ada Lovelace"
        assert metadata["interview"]["target_role"] == "Machine Learning (ML) Engineer"
        assert metadata["interview"]["interview_date"]
        assert metadata["interview"]["question_count"] == 1
        assert metadata["interview"]["evaluated_question_count"] == 1

    engine.dispose()


def test_interview_create_and_response_use_conservatively_parsed_jd_role(tmp_path) -> None:
    engine, client = _make_client(tmp_path)
    with client:
        _register_and_login(client, "role@example.test")
        response = client.post(
            "/api/interviews/",
            json={
                "job_description": (
                    "Machine Learning (ML) Engineer will build model-serving systems."
                )
            },
        )
        assert response.status_code == 201
        assert response.json()["target_role"] == "Machine Learning (ML) Engineer"
    engine.dispose()


def test_no_saved_answers_returns_validation_error_without_groq_call(tmp_path, monkeypatch) -> None:
    engine, client = _make_client(tmp_path)
    counter = {"calls": 0}
    monkeypatch.setattr("groq.Groq", _fake_groq(counter))

    with client:
        _register_and_login(client, "empty@example.test")
        interview_id, _ = _make_completed_interview(client, engine, add_answer=False)
        response = client.post(f"/api/interviews/{interview_id}/evaluation")
        assert response.status_code == 422
        assert counter["calls"] == 0

    engine.dispose()


def test_blank_persisted_answer_returns_validation_error(tmp_path, monkeypatch) -> None:
    engine, client = _make_client(tmp_path)
    counter = {"calls": 0}
    monkeypatch.setattr("groq.Groq", _fake_groq(counter))

    with client:
        _register_and_login(client, "blank@example.test")
        interview_id, answer_id = _make_completed_interview(client, engine)
        with SessionLocal(bind=engine) as session:
            answer = session.get(InterviewAnswer, UUID(answer_id))
            assert answer is not None
            answer.answer_text = "   "
            session.commit()

        response = client.post(f"/api/interviews/{interview_id}/evaluation")
        assert response.status_code == 422
        assert counter["calls"] == 0

    engine.dispose()


def test_groq_timeout_returns_generic_failure_and_does_not_persist(tmp_path, monkeypatch) -> None:
    engine, client = _make_client(tmp_path)

    class TimeoutGroq:
        def __init__(self, **_kwargs) -> None:
            self.chat = SimpleNamespace(
                completions=SimpleNamespace(create=lambda **_kw: (_ for _ in ()).throw(TimeoutError()))
            )

    monkeypatch.setattr("groq.Groq", TimeoutGroq)
    with client:
        _register_and_login(client, "timeout@example.test")
        interview_id, _ = _make_completed_interview(client, engine)
        response = client.post(f"/api/interviews/{interview_id}/evaluation")
        assert response.status_code == 502
        assert "You can safely retry" in response.json()["detail"]
        assert client.get(f"/api/interviews/{interview_id}/evaluation").status_code == 404

    engine.dispose()


def test_groq_provider_failure_returns_generic_gateway_error(tmp_path, monkeypatch) -> None:
    engine, client = _make_client(tmp_path)

    class FailedGroq:
        def __init__(self, **_kwargs) -> None:
            self.chat = SimpleNamespace(
                completions=SimpleNamespace(create=self.fail)
            )

        @staticmethod
        def fail(**_kwargs):
            raise RuntimeError("mock provider failure")

    monkeypatch.setattr("groq.Groq", FailedGroq)
    with client:
        _register_and_login(client, "failure@example.test")
        interview_id, _ = _make_completed_interview(client, engine)
        response = client.post(f"/api/interviews/{interview_id}/evaluation")
        assert response.status_code == 502
        assert "You can safely retry" in response.json()["detail"]

    engine.dispose()


def test_completion_token_limit_is_logged_without_provider_or_answer_content(
    tmp_path, monkeypatch, caplog
) -> None:
    engine, client = _make_client(tmp_path)

    class BadRequestError(Exception):
        def __init__(self) -> None:
            self.status_code = 400
            self.body = {
                "error": {
                    "code": "json_validate_failed",
                    "message": "max_completion_tokens reached before generating a valid document",
                }
            }
            super().__init__("provider response did not fit the token cap")

    class LimitedGroq:
        def __init__(self, **_kwargs) -> None:
            self.chat = SimpleNamespace(
                completions=SimpleNamespace(create=lambda **_kw: (_ for _ in ()).throw(BadRequestError()))
            )

    monkeypatch.setattr("groq.Groq", LimitedGroq)
    with client:
        _register_and_login(client, "token-limit@example.test")
        interview_id, _ = _make_completed_interview(client, engine)
        response = client.post(f"/api/interviews/{interview_id}/evaluation")

        assert response.status_code == 502
        assert "You can safely retry" in response.json()["detail"]
        assert "stage=provider_request" in caplog.text
        assert "provider_status=400" in caplog.text
        assert "provider_code=json_validate_failed" in caplog.text
        assert "rejection_category=completion_token_limit" in caplog.text
        assert ANSWER_TEXT not in caplog.text
        assert "test-groq-key" not in caplog.text

    engine.dispose()


def test_unmatched_transcript_evidence_is_rejected(tmp_path, monkeypatch) -> None:
    engine, client = _make_client(tmp_path)
    monkeypatch.setattr("groq.Groq", _fake_groq({"calls": 0}, invalid_evidence=True))

    with client:
        _register_and_login(client, "evidence@example.test")
        interview_id, _ = _make_completed_interview(client, engine)
        response = client.post(f"/api/interviews/{interview_id}/evaluation")
        assert response.status_code == 502
        assert "evidence could not be verified" in response.json()["detail"]
        assert client.get(f"/api/interviews/{interview_id}/evaluation").status_code == 404

    engine.dispose()


def test_invalid_structured_response_is_rejected_without_report(tmp_path, monkeypatch) -> None:
    engine, client = _make_client(tmp_path)
    monkeypatch.setattr(
        "groq.Groq",
        _fake_groq({"calls": 0}, invalid_structured_response=True),
    )
    with client:
        _register_and_login(client, "invalid-structure@example.test")
        interview_id, _ = _make_completed_interview(client, engine)
        response = client.post(f"/api/interviews/{interview_id}/evaluation")
        assert response.status_code == 502
        assert client.get(f"/api/interviews/{interview_id}/evaluation").status_code == 404
    engine.dispose()


def test_persistence_failure_rolls_back_and_returns_safe_retry_message(tmp_path, monkeypatch) -> None:
    engine, client = _make_client(tmp_path)
    monkeypatch.setattr("groq.Groq", _fake_groq({"calls": 0}))
    with client:
        _register_and_login(client, "persistence@example.test")
        interview_id, _ = _make_completed_interview(client, engine)

        def fail_commit(_session):
            raise SQLAlchemyError("database write failed")

        with monkeypatch.context() as patcher:
            patcher.setattr(Session, "commit", fail_commit)
            response = client.post(f"/api/interviews/{interview_id}/evaluation")

        assert response.status_code == 503
        assert "could not be saved" in response.json()["detail"]
        with SessionLocal(bind=engine) as session:
            assert session.scalar(select(func.count(EvaluationReport.id))) == 0
    engine.dispose()


def test_retry_after_provider_failure_persists_single_report(tmp_path, monkeypatch) -> None:
    engine, client = _make_client(tmp_path)
    attempts = {"count": 0}
    successful_groq = _fake_groq({"calls": 0})

    class FlakyGroq:
        def __init__(self, **_kwargs) -> None:
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

        def create(self, **kwargs):
            attempts["count"] += 1
            if attempts["count"] == 1:
                raise TimeoutError("temporary test failure")
            return successful_groq().chat.completions.create(**kwargs)

    monkeypatch.setattr("groq.Groq", FlakyGroq)
    with client:
        _register_and_login(client, "retry@example.test")
        interview_id, _ = _make_completed_interview(client, engine)
        failed = client.post(f"/api/interviews/{interview_id}/evaluation")
        assert failed.status_code == 502
        assert client.get(f"/api/interviews/{interview_id}/evaluation").status_code == 404

        succeeded = client.post(f"/api/interviews/{interview_id}/evaluation")
        assert succeeded.status_code == 200
        repeated = client.post(f"/api/interviews/{interview_id}/evaluation")
        assert repeated.status_code == 200
        assert repeated.json()["id"] == succeeded.json()["id"]
        assert attempts["count"] == 2
        with SessionLocal(bind=engine) as session:
            assert session.scalar(select(func.count(EvaluationReport.id))) == 1
    engine.dispose()


def test_old_answer_level_report_is_upgraded_in_place_without_duplicate_report(
    tmp_path, monkeypatch
) -> None:
    engine, client = _make_client(tmp_path)
    monkeypatch.setattr("groq.Groq", _fake_groq({"calls": 0}))
    with client:
        _register_and_login(client, "legacy-report@example.test")
        interview_id, _ = _make_completed_interview(client, engine)
        with SessionLocal(bind=engine) as session:
            previous = EvaluationReport(
                interview_id=UUID(interview_id),
                overall_score=43,
                evaluation_data={"rubric_version": "a9-v1", "answer_evaluations": []},
                strengths=[],
                improvement_areas=[],
            )
            session.add(previous)
            session.commit()
            previous_id = str(previous.id)

        upgraded = client.post(f"/api/interviews/{interview_id}/evaluation")
        retrieved = client.get(f"/api/interviews/{interview_id}/evaluation")
        assert upgraded.status_code == retrieved.status_code == 200
        assert upgraded.json()["id"] == retrieved.json()["id"] == previous_id
        assert upgraded.json()["evaluation_data"]["rubric_version"] == "a9-v2"
        with SessionLocal(bind=engine) as session:
            assert session.scalar(select(func.count(EvaluationReport.id))) == 1
    engine.dispose()


def test_invalid_interview_and_user_ownership_are_not_disclosed(tmp_path) -> None:
    engine, client = _make_client(tmp_path)
    with client:
        _register_and_login(client, "owner@example.test")
        interview_id, _ = _make_completed_interview(client, engine)
        assert client.post(f"/api/interviews/{uuid4()}/evaluation").status_code == 404

        client.headers.pop("Authorization")
        _register_and_login(client, "other@example.test")
        assert client.post(f"/api/interviews/{interview_id}/evaluation").status_code == 404

    engine.dispose()


def test_missing_groq_credentials_returns_service_unavailable(tmp_path) -> None:
    engine, client = _make_client(tmp_path, groq_api_key=None)
    with client:
        _register_and_login(client, "no-provider@example.test")
        interview_id, _ = _make_completed_interview(client, engine)
        response = client.post(f"/api/interviews/{interview_id}/evaluation")
        assert response.status_code == 503

    engine.dispose()


class _SchemaRejected(Exception):
    """Groq's 400 when its after-the-fact schema check rejects the report."""

    def __init__(self) -> None:
        self.status_code = 400
        self.body = {
            "error": {
                "code": "json_validate_failed",
                "message": "Generated JSON does not match the expected schema.",
            }
        }
        super().__init__("schema check failed")


def _groq_failing_first(attempts: list[dict], failure):
    """Fail the first request with ``failure``, then answer like the normal fake."""
    successful_groq = _fake_groq({"calls": 0})

    class FirstAttemptFails:
        def __init__(self, **_kwargs) -> None:
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

        def create(self, **kwargs):
            attempts.append(kwargs)
            if len(attempts) == 1:
                return failure()
            return successful_groq().chat.completions.create(**kwargs)

    return FirstAttemptFails


def test_report_rejected_by_groq_schema_check_is_requested_once_more(
    tmp_path, monkeypatch, caplog
) -> None:
    engine, client = _make_client(tmp_path)
    attempts: list[dict] = []

    def reject():
        raise _SchemaRejected()

    monkeypatch.setattr("groq.Groq", _groq_failing_first(attempts, reject))
    with client:
        _register_and_login(client, "schema-retry@example.test")
        interview_id, _ = _make_completed_interview(client, engine)
        response = client.post(f"/api/interviews/{interview_id}/evaluation")

        assert response.status_code == 200
        assert len(attempts) == 2
        assert attempts[0]["messages"] == attempts[1]["messages"]
        assert "category=provider_structured_output_rejected" in caplog.text
        assert ANSWER_TEXT not in caplog.text
        with SessionLocal(bind=engine) as session:
            assert session.scalar(select(func.count(EvaluationReport.id))) == 1
    engine.dispose()


def test_report_missing_a_required_field_is_requested_once_more(tmp_path, monkeypatch) -> None:
    engine, client = _make_client(tmp_path)
    attempts: list[dict] = []

    def incomplete():
        # The shape seen live: the interview-level fields are left out.
        message = SimpleNamespace(content=json.dumps({"answer_evaluations": []}), refusal=None)
        return SimpleNamespace(choices=[SimpleNamespace(message=message)])

    monkeypatch.setattr("groq.Groq", _groq_failing_first(attempts, incomplete))
    with client:
        _register_and_login(client, "missing-field-retry@example.test")
        interview_id, _ = _make_completed_interview(client, engine)
        response = client.post(f"/api/interviews/{interview_id}/evaluation")

        assert response.status_code == 200
        assert len(attempts) == 2
    engine.dispose()


def test_repeated_structure_failures_stop_after_two_attempts(tmp_path, monkeypatch) -> None:
    engine, client = _make_client(tmp_path)
    counter = {"calls": 0}
    monkeypatch.setattr("groq.Groq", _fake_groq(counter, invalid_structured_response=True))
    with client:
        _register_and_login(client, "structure-twice@example.test")
        interview_id, _ = _make_completed_interview(client, engine)
        response = client.post(f"/api/interviews/{interview_id}/evaluation")

        assert response.status_code == 502
        assert counter["calls"] == 2
        assert client.get(f"/api/interviews/{interview_id}/evaluation").status_code == 404
    engine.dispose()


def test_ungrounded_evidence_is_not_retried(tmp_path, monkeypatch) -> None:
    engine, client = _make_client(tmp_path)
    counter = {"calls": 0}
    monkeypatch.setattr("groq.Groq", _fake_groq(counter, invalid_evidence=True))
    with client:
        _register_and_login(client, "evidence-once@example.test")
        interview_id, _ = _make_completed_interview(client, engine)
        response = client.post(f"/api/interviews/{interview_id}/evaluation")

        assert response.status_code == 502
        assert counter["calls"] == 1
    engine.dispose()


def test_evaluation_prompt_names_every_required_report_field(tmp_path, monkeypatch) -> None:
    engine, client = _make_client(tmp_path)
    request_args: dict[str, object] = {}
    monkeypatch.setattr("groq.Groq", _fake_groq({"calls": 0}, request_args=request_args))
    with client:
        _register_and_login(client, "prompt-fields@example.test")
        interview_id, _ = _make_completed_interview(client, engine)
        assert client.post(f"/api/interviews/{interview_id}/evaluation").status_code == 200

    system_prompt = request_args["messages"][0]["content"]
    for field in (
        "answer_evaluations",
        "interview_summary",
        "strengths",
        "improvement_areas",
        "recommendations",
        "evidence_quotes",
        "answer_ids",
    ):
        assert field in system_prompt
    assert "Do not add any other fields" in system_prompt
    engine.dispose()
