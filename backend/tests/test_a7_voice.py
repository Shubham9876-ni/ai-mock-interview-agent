"""A7 voice-session ownership, context, and lifecycle tests without live providers."""

from collections.abc import Generator
from uuid import uuid4

import backend.app.voice.pipeline as pipeline_module
import backend.app.voice.session_manager as session_manager_module
import pytest
from backend.app.auth.passwords import hash_password
from backend.app.core.config import Settings
from backend.app.interview.engine import OpeningTurn as engine_opening
from backend.app.db.base import Base
from backend.app.db.session import SessionLocal, create_database_engine, get_db
from backend.app.main import create_app
from backend.app.models import Document, InterviewQuestion, InterviewSession, User
from backend.app.voice.context import (
    PreparedQuestion,
    VoiceInterviewContext,
    VoiceInterviewNotFound,
    build_interviewer_instruction,
    load_voice_interview_context,
)
from backend.app.voice.pipeline import (
    PipelineRuntime,
    VoiceProviderConfigurationError,
    validate_voice_provider_configuration,
)
from backend.app.voice.session_manager import VoiceSessionManager
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

RESUME = (
    "Ada Lovelace\nSUMMARY\nEarly career data engineer\nSKILLS\nPython, SQL\n"
    "PROJECTS\nBuilt a weather data pipeline with Python.\n"
    "EDUCATION\nBSc Computer Science"
)
JOB_DESCRIPTION = "Job Title: Data Engineer\nRequired Skills:\n- Python\n- SQL"


@pytest.fixture
def voice_api(tmp_path, monkeypatch: pytest.MonkeyPatch):
    """Provide isolated SQLite, uploads, auth, and configured-but-mocked providers."""
    import backend.app.voice.context as voice_context

    uploads = tmp_path / "uploads"
    uploads.mkdir()
    resume_file = uploads / "resume.txt"
    resume_file.write_text(RESUME, encoding="utf-8")
    monkeypatch.setattr(voice_context, "UPLOADS_DIRECTORY", uploads)

    engine = create_database_engine(f"sqlite:///{tmp_path / 'a7.db'}")
    Base.metadata.create_all(engine)
    with SessionLocal(bind=engine) as seed:
        user = User(name="Interview Candidate", email="a7@example.test", hashed_password=hash_password("TestPassword123!"))
        seed.add(user)
        seed.flush()
        owner_document = Document(
            user_id=user.id,
            original_filename="resume.txt",
            file_type="txt",
            file_path="resume.txt",
            document_type="resume",
        )
        seed.add(owner_document)
        seed.flush()
        interview = InterviewSession(
            user_id=user.id,
            document_id=owner_document.id,
            job_description=JOB_DESCRIPTION,
            target_role="Data Engineer",
            interview_status="created",
        )
        seed.add(interview)
        seed.flush()
        seed.add(
            InterviewQuestion(
                interview_id=interview.id,
                question_text="You built a weather data pipeline with Python. How did you handle missing values?",
                category="resume_based",
                difficulty="medium",
                supporting_evidence=["Built a weather data pipeline with Python."],
                question_order=1,
            )
        )
        seed.commit()
        user_id = user.id
        interview_id = interview.id

    def session_override() -> Generator[Session, None, None]:
        with SessionLocal(bind=engine) as db_session:
            yield db_session

    settings = Settings(
        _env_file=None,
        jwt_secret="a7-test-secret-that-is-only-for-tests",
        groq_api_key="test-groq-key",
        deepgram_api_key="test-deepgram-key",
        cartesia_api_key="test-cartesia-key",
        cartesia_voice_id="test-voice",
        pipecat_ice_servers='[{"urls":["stun:stun.example.test:3478"]}]',
    )
    application = create_app(settings)
    application.dependency_overrides[get_db] = session_override
    with TestClient(application) as client:
        login = client.post(
            "/api/auth/login",
            json={"email": "a7@example.test", "password": "TestPassword123!"},
        )
        assert login.status_code == 200
        client.headers.update({"Authorization": f"Bearer {login.json()['access_token']}"})
        yield client, engine, user_id, interview_id
    engine.dispose()


def test_context_uses_owned_resume_and_persisted_questions(voice_api) -> None:
    _client, engine, user_id, interview_id = voice_api
    with SessionLocal(bind=engine) as session:
        owner = session.get(User, user_id)
        assert owner is not None
        context = load_voice_interview_context(session, interview_id=interview_id, user=owner)

    prompt = build_interviewer_instruction(context)
    assert context.target_role == "Data Engineer"
    assert context.candidate_name == "Ada Lovelace"
    assert context.questions[0].text.startswith("You built a weather data pipeline")
    assert context.questions[0].supporting_evidence == ("Built a weather data pipeline with Python.",)
    assert "weather data pipeline" in (context.resume_text or "")
    # The engine supplies each question through a developer instruction, so the
    # system prompt keeps the role, JD and resume facts but no question list.
    assert "Data Engineer" in prompt
    assert "Saved interview questions" not in prompt
    assert context.questions[0].text not in prompt
    assert "never imply an unlisted skill" in prompt


def test_context_rejects_an_interview_owned_by_another_user(voice_api) -> None:
    _client, engine, _user_id, interview_id = voice_api
    with SessionLocal(bind=engine) as session:
        other_user = User(
            name="Other Account",
            email="other-a7@example.test",
            hashed_password=hash_password("TestPassword123!"),
        )
        session.add(other_user)
        session.commit()
        with pytest.raises(VoiceInterviewNotFound):
            load_voice_interview_context(session, interview_id=interview_id, user=other_user)


def test_voice_provider_configuration_fails_without_secrets() -> None:
    with pytest.raises(VoiceProviderConfigurationError):
        validate_voice_provider_configuration(Settings(_env_file=None))


def test_backend_blank_provider_placeholders_fall_back_to_existing_server_env(tmp_path) -> None:
    server_env = tmp_path / "server.env"
    backend_env = tmp_path / "backend.env"
    server_env.write_text(
        "DEEPGRAM_API_KEY=server-deepgram\nCARTESIA_API_KEY=server-cartesia\n",
        encoding="utf-8",
    )
    backend_env.write_text(
        "DEEPGRAM_API_KEY=\nCARTESIA_API_KEY=\nGROQ_API_KEY=backend-groq\n",
        encoding="utf-8",
    )
    settings = Settings(_env_file=(server_env, backend_env))
    assert settings.deepgram_api_key is not None
    assert settings.deepgram_api_key.get_secret_value() == "server-deepgram"
    assert settings.cartesia_api_key is not None
    assert settings.cartesia_api_key.get_secret_value() == "server-cartesia"
    assert settings.groq_api_key is not None
    assert settings.groq_api_key.get_secret_value() == "backend-groq"


def test_pipeline_construction_uses_deepgram_groq_cartesia_cascade(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Build the Pipecat graph with fakes, without hardware or provider calls."""
    import asyncio

    captured = {}

    class FakeTransport:
        def __init__(self, **_kwargs):
            pass

        def input(self):
            return "transport.input"

        def output(self):
            return "transport.output"

        def event_handler(self, _name):
            return lambda handler: handler

    class FakeService:
        class Settings:
            def __init__(self, **kwargs):
                self.values = kwargs

        def __init__(self, **kwargs):
            self.kwargs = kwargs
            captured.setdefault("services", {})[type(self).__name__] = kwargs

        def event_handler(self, name):
            def register(handler):
                captured[name] = handler
                return handler

            return register

    class FakeContext:
        def __init__(self):
            self.messages = []
            captured["context"] = self

        def get_messages(self):
            return list(self.messages)

        def set_messages(self, messages):
            self.messages = list(messages)

    class FakeWorker:
        def __init__(self, pipeline, **_kwargs):
            captured["processors"] = pipeline.processors
            self.rtvi = self
            self.handlers = {}
            self.frames = []

        def event_handler(self, name):
            def register(handler):
                self.handlers[name] = handler
                return handler

            return register

        async def queue_frames(self, frames):
            self.frames.extend(frames)

        async def send_server_message(self, data):
            captured.setdefault("server_messages", []).append(data)

    class FakeRunner:
        def __init__(self, **_kwargs):
            self.cancelled = asyncio.Event()

        async def add_workers(self, _worker):
            return None

        async def run(self):
            await self.cancelled.wait()

        async def cancel(self):
            self.cancelled.set()

    class FakePipeline:
        def __init__(self, processors):
            self.processors = processors

    class FakeVAD:
        def __init__(self, **kwargs):
            captured["vad_params"] = kwargs

    class FakeAggregators:
        def __init__(self, *_args, **_kwargs):
            pass

        def event_handler(self, name):
            def register(handler):
                captured[name] = handler
                return handler

            return register

    class FakeParams:
        def __init__(self, **kwargs):
            captured.setdefault("params", []).append(kwargs)

    monkeypatch.setattr(pipeline_module, "SmallWebRTCTransport", FakeTransport)
    monkeypatch.setattr(pipeline_module, "DeepgramSTTService", type("FakeSTT", (FakeService,), {}))
    monkeypatch.setattr(pipeline_module, "CartesiaTTSService", type("FakeTTS", (FakeService,), {}))
    monkeypatch.setattr(pipeline_module, "InterviewGroqLLMService", type("FakeLLM", (FakeService,), {}))
    monkeypatch.setattr(pipeline_module, "SileroVADAnalyzer", FakeVAD)
    monkeypatch.setattr(pipeline_module, "LLMContext", FakeContext)
    monkeypatch.setattr(
        pipeline_module,
        "LLMContextAggregatorPair",
        lambda *_args, **_kwargs: (FakeAggregators(), FakeAggregators()),
    )
    monkeypatch.setattr(pipeline_module, "LLMUserAggregatorParams", FakeParams)
    monkeypatch.setattr(pipeline_module, "Pipeline", FakePipeline)
    monkeypatch.setattr(pipeline_module, "PipelineWorker", FakeWorker)
    monkeypatch.setattr(pipeline_module, "PipelineParams", FakeParams)
    monkeypatch.setattr(pipeline_module, "TransportParams", FakeParams)
    monkeypatch.setattr(pipeline_module, "WorkerRunner", FakeRunner)
    monkeypatch.setattr(
        pipeline_module,
        "initial_voice_instruction",
        lambda _interview_id: engine_opening(
            "Begin the prepared mock interview now and welcome the candidate.",
            "How did you validate your pipeline?",
        ),
    )
    completed = []
    monkeypatch.setattr(pipeline_module, "complete_voice_interview", completed.append)

    async def scenario() -> None:
        context = VoiceInterviewContext(
            interview_id=uuid4(),
            candidate_name="Ada Lovelace",
            target_role="Data Engineer",
            job_description="Use Python for data systems.",
            resume_profile=None,
            resume_text="Built a Python weather data pipeline.",
            questions=(
                PreparedQuestion(
                    text="How did you validate your pipeline?",
                    category="resume_based",
                    supporting_evidence=("Built a Python weather data pipeline.",),
                ),
            ),
        )
        runtime = await pipeline_module.start_interview_pipeline(
            connection=object(),
            context=context,
            settings=Settings(
                _env_file=None,
                groq_api_key="groq-test",
                deepgram_api_key="deepgram-test",
                cartesia_api_key="cartesia-test",
            ),
            on_connected=lambda: asyncio.sleep(0),
            on_disconnected=lambda: asyncio.sleep(0),
        )
        processors = captured["processors"]
        assert processors[0] == "transport.input"
        assert type(processors[1]).__name__ == "FakeSTT"
        assert processors[2].__class__ is FakeAggregators
        assert type(processors[3]).__name__ == "LiveInterviewTurnProcessor"
        assert type(processors[4]).__name__ == "VoiceTimingProcessor"
        assert type(processors[5]).__name__ == "FakeLLM"
        assert type(processors[6]).__name__ == "VoiceTimingProcessor"
        assert type(processors[7]).__name__ == "QuestionReader"
        assert type(processors[8]).__name__ == "FakeTTS"
        assert processors[9] == "transport.output"
        assert type(processors[10]).__name__ == "VoiceTimingProcessor"
        assert processors[11].__class__ is FakeAggregators
        # VAD stop is Pipecat's recommended 0.2 s; Deepgram endpointing is separate.
        assert captured["vad_params"]["params"].stop_secs == 0.2
        deepgram_settings = captured["services"]["FakeSTT"]["settings"].values
        assert deepgram_settings["endpointing"] == 600
        assert deepgram_settings["interim_results"] is True
        llm_settings = captured["services"]["FakeLLM"]["settings"]
        assert llm_settings.reasoning_effort == "low"
        assert llm_settings.max_completion_tokens == pipeline_module.LLM_MAX_COMPLETION_TOKENS
        strategies = next(p for p in captured["params"] if "user_turn_strategies" in p)
        assert type(strategies["user_turn_strategies"].start[0]).__name__ == (
            "MinWordsUserTurnStartStrategy"
        )
        # Pipecat 1.18 calls on_user_turn_stopped(aggregator, strategy, message).
        await captured["on_user_turn_stopped"](
            None, object(), type("Message", (), {"content": "My answer"})()
        )
        worker = runtime.worker
        await captured["on_assistant_turn_stopped"](
            None, type("Turn", (), {"interrupted": True, "content": ""})()
        )
        await captured["on_assistant_turn_stopped"](
            None, type("Turn", (), {"interrupted": False, "content": "Thank you. That concludes the interview."})()
        )
        assert completed == [context.interview_id]
        await worker.handlers["on_client_ready"](None)
        opening = captured["context"].messages[-1]
        assert opening["role"] == "developer"
        assert "Begin the prepared mock interview now" in opening["content"]
        assert type(worker.frames[0]).__name__ == "LLMRunFrame"
        # When the bot starts speaking the opening question, the browser is told
        # once to re-read the saved question state.
        notify = next(
            p._on_bot_started_speaking
            for p in processors
            if getattr(p, "_on_bot_started_speaking", None) is not None
        )
        await notify()
        await notify()
        assert captured["server_messages"] == [
            {
                "type": "interview_question_changed",
                "turn_id": "t0",
                "followup_count": 0,
                "followup_prompt": None,
            }
        ]
        await runtime.runner.cancel()
        await runtime.task

    asyncio.run(scenario())


def test_session_creation_rejects_duplicates_and_allows_reconnect_after_disconnect() -> None:
    import asyncio

    async def scenario() -> None:
        manager = VoiceSessionManager(Settings(_env_file=None))
        context = VoiceInterviewContext(
            interview_id=uuid4(),
            candidate_name=None,
            target_role="Data Engineer",
            job_description="Build data systems",
            resume_profile=None,
            resume_text=None,
            questions=(),
        )
        first = await manager.create_session(
            interview_id=context.interview_id,
            owner_id=uuid4(),
            context=context,
        )
        with pytest.raises(Exception) as duplicate:
            await manager.create_session(
                interview_id=context.interview_id,
                owner_id=first.owner_id,
                context=context,
            )
        assert getattr(duplicate.value, "status_code", None) == 409
        await manager.mark_disconnected(first)
        second = await manager.create_session(
            interview_id=context.interview_id,
            owner_id=first.owner_id,
            context=context,
        )
        assert second.id != first.id
        await manager.shutdown()

    asyncio.run(scenario())


def test_authenticated_start_signaling_ownership_and_explicit_end(
    voice_api, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _engine, _user_id, interview_id = voice_api
    start = client.post("/api/voice/sessions", params={"interview_id": str(interview_id)})
    assert start.status_code == 201, start.text
    session_id = start.json()["session_id"]
    assert start.json()["offer_url"].endswith(f"/voice/sessions/{session_id}/offer")
    assert start.json()["ice_servers"] == [
        {
            "urls": ["stun:stun.example.test:3478"],
            "username": None,
            "credential": None,
            "credentialType": "password",
        }
    ]

    duplicate = client.post("/api/voice/sessions", params={"interview_id": str(interview_id)})
    assert duplicate.status_code == 409
    status = client.get(f"/api/voice/sessions/{session_id}")
    assert status.status_code == 200
    assert status.json()["status"] == "starting"

    manager = client.app.state.voice_sessions
    captured_patch = {}

    class FakeConnection:
        pc_id = "a7-test-peer"

        async def disconnect(self):
            return None

    class FakeRunner:
        async def cancel(self):
            return None

    async def fake_pipeline(**_kwargs):
        import asyncio

        return PipelineRuntime(
            transport=None,
            runner=FakeRunner(),
            worker=None,
            task=asyncio.create_task(asyncio.sleep(0)),
        )

    async def fake_offer(offer, callback):
        assert offer.type == "offer"
        await callback(FakeConnection())
        return {"sdp": "test-answer", "type": "answer", "pc_id": "a7-test-peer"}

    async def fake_patch(patch):
        captured_patch["request"] = patch

    monkeypatch.setattr(session_manager_module, "start_interview_pipeline", fake_pipeline)
    monkeypatch.setattr(manager.request_handler, "handle_web_request", fake_offer)
    monkeypatch.setattr(manager.request_handler, "handle_patch_request", fake_patch)
    offer = client.post(
        f"/api/voice/sessions/{session_id}/offer",
        json={"sdp": "test-offer", "type": "offer"},
    )
    assert offer.status_code == 200
    assert offer.json()["pc_id"] == "a7-test-peer"
    patched = client.patch(
        f"/api/voice/sessions/{session_id}/offer",
        json={
            "pc_id": "a7-test-peer",
            "candidates": [
                {"candidate": "candidate:test", "sdp_mid": "0", "sdp_mline_index": 0}
            ],
        },
    )
    assert patched.status_code == 204
    assert captured_patch["request"].pc_id == "a7-test-peer"

    client.headers.pop("Authorization")
    assert client.get(f"/api/voice/sessions/{session_id}").status_code == 401

    login = client.post(
        "/api/auth/login",
        json={"email": "a7@example.test", "password": "TestPassword123!"},
    )
    client.headers.update({"Authorization": f"Bearer {login.json()['access_token']}"})
    registration = client.post(
        "/api/auth/register",
        json={"name": "Second User", "email": "second-a7@example.test", "password": "TestPassword123!"},
    )
    assert registration.status_code == 201
    second_login = client.post(
        "/api/auth/login",
        json={"email": "second-a7@example.test", "password": "TestPassword123!"},
    )
    client.headers.update({"Authorization": f"Bearer {second_login.json()['access_token']}"})
    assert client.get(f"/api/voice/sessions/{session_id}").status_code == 404
    client.headers.update({"Authorization": f"Bearer {login.json()['access_token']}"})
    ended = client.post(f"/api/voice/sessions/{session_id}/end", json={"status": "completed"})
    assert ended.status_code == 200
    assert ended.json()["status"] == "ended"


def test_discarding_failed_voice_connection_preserves_interview_for_reconnect(voice_api) -> None:
    client, engine, _user_id, interview_id = voice_api
    first = client.post("/api/voice/sessions", params={"interview_id": str(interview_id)})
    assert first.status_code == 201
    discarded = client.delete(f"/api/voice/sessions/{first.json()['session_id']}")
    assert discarded.status_code == 204

    with SessionLocal(bind=engine) as session:
        interview = session.get(InterviewSession, interview_id)
        assert interview is not None
        assert interview.interview_status == "in_progress"

    retry = client.post("/api/voice/sessions", params={"interview_id": str(interview_id)})
    assert retry.status_code == 201
    assert retry.json()["session_id"] != first.json()["session_id"]
    assert client.delete(f"/api/voice/sessions/{retry.json()['session_id']}").status_code == 204
