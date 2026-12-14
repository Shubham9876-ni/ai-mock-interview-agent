"""Webcam frame handling, aggregate analytics, and ownership regression tests."""

from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.auth.passwords import hash_password
from backend.app.core.config import Settings
from backend.app.db.base import Base
from backend.app.db.session import SessionLocal, create_database_engine, get_db
from backend.app.interview.engine import end_interview
from backend.app.models import InterviewSession, User, WebcamSession
from backend.app.vision.frame_analyzer import (
    FrameAnalysis,
    YuNetFrameAnalyzer,
    analyze_detections,
    classify_head_direction,
    estimate_head_pose,
)
from backend.app.vision.session_service import (
    WebcamFrameRateLimited,
    WebcamSessionConflict,
    record_frame,
    start_monitoring,
)


@pytest.fixture
def webcam_db(tmp_path) -> Generator[tuple[Session, object, User, InterviewSession], None, None]:
    engine = create_database_engine(f"sqlite:///{tmp_path / 'webcam.db'}")
    Base.metadata.create_all(engine)
    session = SessionLocal(bind=engine)
    owner = User(
        name="Camera Test Owner",
        email="webcam-owner@example.test",
        hashed_password=hash_password("WebcamTestPassword123!"),
    )
    session.add(owner)
    session.flush()
    interview = InterviewSession(
        user_id=owner.id,
        job_description="Software engineer role",
        target_role="Software Engineer",
        interview_status="in_progress",
    )
    session.add(interview)
    session.commit()
    yield session, engine, owner, interview
    session.close()
    engine.dispose()


def _api_client(engine, owner: User, *, settings: Settings | None = None) -> TestClient:
    from backend.app.main import create_app

    application = create_app(
        settings
        or Settings(
            _env_file=None,
            jwt_secret="webcam-api-test-secret-long-enough-for-hs256",
            webcam_sample_interval_seconds=2.0,
        )
    )

    def override_db():
        with SessionLocal(bind=engine) as request_session:
            yield request_session

    application.dependency_overrides[get_db] = override_db
    client = TestClient(application)
    login = client.post(
        "/api/auth/login",
        json={"email": owner.email, "password": "WebcamTestPassword123!"},
    )
    assert login.status_code == 200
    client.headers.update({"Authorization": f"Bearer {login.json()['access_token']}"})
    return client


def _jpeg_frame() -> bytes:
    okay, frame = cv2.imencode(".jpg", np.zeros((240, 320, 3), dtype=np.uint8))
    assert okay
    return frame.tobytes()


def test_yunet_decodes_frame_and_reports_no_face_without_retaining_it() -> None:
    analyzer = YuNetFrameAnalyzer()
    analysis = analyzer.analyze(_jpeg_frame(), yaw_threshold=25.0, pitch_threshold=20.0)
    assert analysis == FrameAnalysis(face_count=0, head_direction=None, looking_away=False)


def test_invalid_or_oversized_frame_is_rejected() -> None:
    analyzer = YuNetFrameAnalyzer()
    with pytest.raises(ValueError, match="JPEG"):
        analyzer.analyze(b"not-an-image", yaw_threshold=25.0, pitch_threshold=20.0)


def test_multiple_face_detection_and_head_direction_thresholds() -> None:
    rows = [[0.0] * 15, [0.0] * 15]
    result = analyze_detections(rows, 320, 240)
    assert result.face_count == 2
    assert not result.looking_away
    assert classify_head_direction(0, 24.9) == ("center", False)
    assert classify_head_direction(0, 25.0) == ("right", True)
    assert classify_head_direction(20, 0) == ("down", True)
    single = analyze_detections(
        [[0.0] * 15],
        320,
        240,
        pose_estimator=lambda *_args: (0.0, 30.0),
    )
    assert single.head_direction == "right"
    assert single.looking_away


def test_head_pose_estimator_returns_approximate_direction_for_projected_landmarks() -> None:
    face_model = np.asarray(
        [
            (-225.0, 170.0, -135.0),
            (225.0, 170.0, -135.0),
            (0.0, 0.0, 0.0),
            (-150.0, -150.0, -125.0),
            (150.0, -150.0, -125.0),
        ],
        dtype=np.float64,
    )
    width, height = 320, 240
    camera = np.asarray(
        [[width, 0, width / 2], [0, width, height / 2], [0, 0, 1]],
        dtype=np.float64,
    )
    rotation = np.asarray([[0.0], [np.deg2rad(35)], [0.0]])
    image_points, _ = cv2.projectPoints(
        face_model,
        rotation,
        np.asarray([[0.0], [0.0], [900.0]]),
        camera,
        np.zeros((4, 1)),
    )
    pose = estimate_head_pose(image_points.reshape(-1, 2), width, height)
    assert pose is not None
    assert classify_head_direction(*pose) == ("right", True)


def test_looking_away_confirmation_ignores_short_movement_and_tracks_long_interval(webcam_db) -> None:
    session, _engine, owner, interview = webcam_db
    settings = Settings(_env_file=None, webcam_sample_interval_seconds=2.0, webcam_look_away_confirmation_seconds=4.0)
    start = datetime(2026, 1, 1, tzinfo=UTC)
    row = start_monitoring(
        session,
        interview_id=interview.id,
        user_id=owner.id,
        client_session_id=uuid4(),
        settings=settings,
        now=start,
    )
    record_frame(session, session_id=row.id, user_id=owner.id, analysis=FrameAnalysis(1, "left", True), settings=settings, now=start)
    record_frame(session, session_id=row.id, user_id=owner.id, analysis=FrameAnalysis(1, "center", False), settings=settings, now=start + timedelta(seconds=2))
    assert row.looking_away_seconds == 0
    assert row.looking_away_intervals == []

    away_start = start + timedelta(seconds=4)
    record_frame(session, session_id=row.id, user_id=owner.id, analysis=FrameAnalysis(1, "right", True), settings=settings, now=away_start)
    record_frame(session, session_id=row.id, user_id=owner.id, analysis=FrameAnalysis(1, "right", True), settings=settings, now=away_start + timedelta(seconds=2))
    record_frame(session, session_id=row.id, user_id=owner.id, analysis=FrameAnalysis(1, "right", True), settings=settings, now=away_start + timedelta(seconds=4))
    record_frame(session, session_id=row.id, user_id=owner.id, analysis=FrameAnalysis(1, "center", False), settings=settings, now=away_start + timedelta(seconds=6))
    assert row.looking_away_seconds == 6
    assert len(row.looking_away_intervals) == 1
    assert row.looking_away_intervals[0]["duration_seconds"] == 6
    for seconds in (8, 10):
        record_frame(
            session,
            session_id=row.id,
            user_id=owner.id,
            analysis=FrameAnalysis(1, "right", True),
            settings=settings,
            now=away_start + timedelta(seconds=seconds),
        )
    assert len(row.looking_away_intervals) == 1
    assert row.away_candidate_at is None


def test_frame_sampling_rate_and_one_active_client_per_interview(webcam_db) -> None:
    session, _engine, owner, interview = webcam_db
    settings = Settings(_env_file=None, webcam_sample_interval_seconds=2.0)
    now = datetime(2026, 1, 1, tzinfo=UTC)
    client_session_id = uuid4()
    row = start_monitoring(
        session,
        interview_id=interview.id,
        user_id=owner.id,
        client_session_id=client_session_id,
        settings=settings,
        now=now,
    )
    with pytest.raises(WebcamSessionConflict):
        start_monitoring(
            session,
            interview_id=interview.id,
            user_id=owner.id,
            client_session_id=uuid4(),
            settings=settings,
            now=now,
        )
    record_frame(session, session_id=row.id, user_id=owner.id, analysis=FrameAnalysis(0, None, False), settings=settings, now=now)
    with pytest.raises(WebcamFrameRateLimited):
        record_frame(session, session_id=row.id, user_id=owner.id, analysis=FrameAnalysis(0, None, False), settings=settings, now=now + timedelta(milliseconds=500))


def test_stale_session_can_be_recovered_after_a_browser_disconnect(webcam_db) -> None:
    session, _engine, owner, interview = webcam_db
    settings = Settings(_env_file=None, webcam_max_sample_gap_seconds=6.0)
    now = datetime(2026, 1, 1, tzinfo=UTC)
    row = start_monitoring(
        session,
        interview_id=interview.id,
        user_id=owner.id,
        client_session_id=uuid4(),
        settings=settings,
        now=now,
    )
    resumed = start_monitoring(
        session,
        interview_id=interview.id,
        user_id=owner.id,
        client_session_id=uuid4(),
        settings=settings,
        now=now + timedelta(seconds=13),
    )
    assert resumed.id == row.id
    assert resumed.status == "active"
    assert resumed.monitoring_started_at.replace(tzinfo=UTC) == now + timedelta(seconds=13)


def test_monitoring_aggregates_and_interview_completion_stops_session(webcam_db) -> None:
    session, _engine, owner, interview = webcam_db
    settings = Settings(_env_file=None)
    now = datetime(2026, 1, 1, tzinfo=UTC)
    row = start_monitoring(
        session,
        interview_id=interview.id,
        user_id=owner.id,
        client_session_id=uuid4(),
        settings=settings,
        now=now,
    )
    record_frame(session, session_id=row.id, user_id=owner.id, analysis=FrameAnalysis(2, None, False), settings=settings, now=now + timedelta(seconds=2))
    assert row.multiple_face_event_count == 1
    assert len(row.multiple_face_event_timestamps) == 1
    assert session.scalar(select(WebcamSession).where(WebcamSession.interview_id == interview.id)) is row

    end_interview(session, interview_id=interview.id, user_id=owner.id)
    session.refresh(row)
    assert row.status == "stopped"
    assert row.stopped_at is not None


def test_authenticated_api_enforces_ownership_and_stops_monitoring(webcam_db, monkeypatch) -> None:
    import backend.app.api.routes.webcam as webcam_routes

    session, engine, owner, interview = webcam_db
    monkeypatch.setattr(
        webcam_routes,
        "analyze_frame",
        lambda *_args, **_kwargs: FrameAnalysis(1, "center", False),
    )
    client = _api_client(engine, owner)
    started = client.post(
        f"/api/interviews/{interview.id}/webcam",
        json={"client_session_id": str(uuid4())},
    )
    assert started.status_code == 201
    session_id = started.json()["session_id"]
    sampled = client.post(
        f"/api/interviews/webcam/sessions/{session_id}/frames",
        content=_jpeg_frame(),
        headers={"Content-Type": "image/jpeg"},
    )
    assert sampled.status_code == 200
    assert sampled.json()["face_count"] == 1
    assert "image" not in sampled.json()

    retrieved = client.get(f"/api/interviews/{interview.id}/webcam")
    assert retrieved.status_code == 200
    assert retrieved.json()["face_detected_seconds"] > 0
    assert retrieved.json()["status"] == "active"

    other = User(
        name="Other Test User",
        email="webcam-other@example.test",
        hashed_password=hash_password("WebcamTestPassword123!"),
    )
    session.add(other)
    session.commit()
    other_client = _api_client(engine, other)
    assert other_client.get(f"/api/interviews/{interview.id}/webcam").status_code == 404
    assert other_client.post(f"/api/interviews/webcam/sessions/{session_id}/stop").status_code == 404

    stopped = client.post(f"/api/interviews/webcam/sessions/{session_id}/stop")
    assert stopped.status_code == 200
    assert stopped.json()["status"] == "stopped"
    assert client.post(
        f"/api/interviews/webcam/sessions/{session_id}/frames",
        content=_jpeg_frame(),
        headers={"Content-Type": "image/jpeg"},
    ).status_code == 409
