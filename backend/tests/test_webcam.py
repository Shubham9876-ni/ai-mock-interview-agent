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
    FACE_MODEL_POINTS,
    FACE_SCORE_THRESHOLD,
    MIN_FACE_WIDTH_PIXELS,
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


def _row(x: float, y: float, width: float, height: float) -> list[float]:
    """A detector row with a box of the given size and placeholder landmarks."""
    return [x, y, width, height, *([0.0] * 10), 0.9]


def test_multiple_face_detection_and_head_direction_thresholds() -> None:
    rows = [_row(0, 0, 120, 150), _row(300, 40, 40, 50)]
    result = analyze_detections(rows, 640, 480, pose_estimator=lambda *_args: (0.0, 30.0))
    assert result.face_count == 2
    # Looking away cannot be attributed to the candidate when others are present.
    assert not result.looking_away
    single = analyze_detections(
        [_row(0, 0, 120, 150)],
        640,
        480,
        pose_estimator=lambda *_args: (0.0, 30.0),
    )
    assert single.head_direction == "right"
    assert single.looking_away


# --- H8: head direction from controlled landmark geometry -------------------
#
# Frames are raw (unmirrored) camera images in pixel coordinates: x grows to the
# image's right and y grows DOWN. "right"/"left" are the candidate's own sides,
# so a candidate turning to their right moves their nose toward the image's left.

FRAME_WIDTH, FRAME_HEIGHT = 640, 480
CAMERA = np.asarray(
    [[FRAME_WIDTH, 0, FRAME_WIDTH / 2], [0, FRAME_WIDTH, FRAME_HEIGHT / 2], [0, 0, 1]],
    dtype=np.float64,
)


# A face 400 mm from a 640 px camera: eye centres about 100 px apart, as in a
# real laptop webcam frame.
FACE_DISTANCE_MM = 400.0


def _projected_landmarks(
    pitch: float = 0.0,
    yaw: float = 0.0,
    roll: float = 0.0,
    position: tuple[float, float, float] = (0.0, 0.0, FACE_DISTANCE_MM),
) -> np.ndarray:
    """Project the face model rotated by known angles (degrees) into the image."""
    rotation = (
        cv2.Rodrigues(np.asarray([np.deg2rad(pitch), 0.0, 0.0]))[0]
        @ cv2.Rodrigues(np.asarray([0.0, np.deg2rad(yaw), 0.0]))[0]
        @ cv2.Rodrigues(np.asarray([0.0, 0.0, np.deg2rad(roll)]))[0]
    )
    points, _ = cv2.projectPoints(
        np.asarray(FACE_MODEL_POINTS, dtype=np.float64),
        cv2.Rodrigues(rotation)[0],
        np.asarray(position, dtype=np.float64),
        CAMERA,
        np.zeros(4),
    )
    return points.reshape(-1, 2)


def _hand_made_face(nose_dx: float = 0.0, nose_dy: float = 0.0) -> list[list[float]]:
    """Plain image-space landmarks, independent of the 3D model: eyes above the
    nose, mouth below it. Moving the nose simulates turning or tilting."""
    cx, cy = 320.0, 240.0
    return [
        [cx - 45, cy - 35],
        [cx + 45, cy - 35],
        [cx + nose_dx, cy + nose_dy],
        [cx - 30, cy + 35],
        [cx + 30, cy + 35],
    ]


def _direction(landmarks) -> str:
    pose = estimate_head_pose(landmarks, FRAME_WIDTH, FRAME_HEIGHT)
    return classify_head_direction(*(pose if pose else (None, None)))[0]


def test_face_model_matches_image_orientation() -> None:
    eye_left, eye_right, nose, mouth_left, mouth_right = _projected_landmarks()
    # Eyes appear above the nose and the mouth below it (image y grows downward).
    assert eye_left[1] < nose[1] < mouth_left[1]
    assert eye_right[1] < nose[1] < mouth_right[1]
    assert eye_left[0] < nose[0] < eye_right[0]


def test_frontal_face_is_center() -> None:
    pose = estimate_head_pose(_projected_landmarks(), FRAME_WIDTH, FRAME_HEIGHT)

    assert pose is not None
    assert abs(pose[0]) < 1 and abs(pose[1]) < 1
    assert classify_head_direction(*pose) == ("center", False)
    assert _direction(_hand_made_face()) == "center"


@pytest.mark.parametrize(
    ("pitch", "yaw", "expected"),
    [
        (0, 35, "right"),
        (0, -35, "left"),
        (-30, 0, "up"),
        (30, 0, "down"),
    ],
)
def test_projected_head_turns_are_classified(pitch, yaw, expected) -> None:
    pose = estimate_head_pose(_projected_landmarks(pitch, yaw), FRAME_WIDTH, FRAME_HEIGHT)

    assert pose is not None
    assert pose[0] == pytest.approx(pitch, abs=1)
    assert pose[1] == pytest.approx(yaw, abs=1)
    assert classify_head_direction(*pose) == (expected, True)


@pytest.mark.parametrize(
    ("nose_dx", "nose_dy", "expected"),
    [
        # Candidate turns to their right: nose moves toward the image's left.
        (-40, 0, "right"),
        (40, 0, "left"),
        (0, -20, "up"),
        (0, 28, "down"),
    ],
)
def test_hand_made_landmarks_give_expected_direction(nose_dx, nose_dy, expected) -> None:
    assert _direction(_hand_made_face(nose_dx, nose_dy)) == expected


@pytest.mark.parametrize(
    ("pitch", "yaw", "roll"),
    [(10, 0, 0), (-10, 0, 0), (0, 12, 0), (0, -12, 0), (8, 8, 0), (0, 0, 15)],
)
def test_small_natural_movements_stay_center(pitch, yaw, roll) -> None:
    assert _direction(_projected_landmarks(pitch, yaw, roll)) == "center"


def test_landmark_noise_on_a_frontal_face_does_not_change_direction() -> None:
    rng = np.random.default_rng(8)
    frontal = _projected_landmarks()

    directions = {
        _direction(frontal + rng.normal(0.0, 2.0, frontal.shape)) for _ in range(100)
    }

    assert directions == {"center"}


def _rotation_facing_camera(position: tuple[float, float, float]) -> np.ndarray:
    """Rotation that points the face (model -z) straight at the camera."""
    forward = -np.asarray(position, dtype=np.float64)
    z_axis = -forward / np.linalg.norm(forward)
    x_axis = np.cross([0.0, 1.0, 0.0], z_axis)
    x_axis /= np.linalg.norm(x_axis)
    return np.stack([x_axis, np.cross(z_axis, x_axis), z_axis], axis=1)


@pytest.mark.parametrize("position", [(120.0, 0.0, 400.0), (-120.0, 0.0, 400.0), (0.0, 90.0, 400.0), (0.0, -90.0, 400.0)])
def test_off_centre_face_looking_at_the_camera_is_center(position) -> None:
    # The face sits to one side of the frame but turns to look at the lens; it
    # must not read as looking away just because it is off the optical axis.
    points, _ = cv2.projectPoints(
        np.asarray(FACE_MODEL_POINTS, dtype=np.float64),
        cv2.Rodrigues(_rotation_facing_camera(position))[0],
        np.asarray(position, dtype=np.float64),
        CAMERA,
        np.zeros(4),
    )
    pose = estimate_head_pose(points.reshape(-1, 2), FRAME_WIDTH, FRAME_HEIGHT)

    assert pose is not None
    assert abs(pose[0]) < 1 and abs(pose[1]) < 1


def test_real_frontal_face_with_head_tilt_is_center() -> None:
    # YuNet landmarks measured on a real 640x480 webcam frame of a candidate
    # facing the screen with the head tilted slightly sideways. The previous
    # face model read this as a 38 degree turn to the right.
    landmarks = [[293, 158], [402, 174], [327, 234], [282, 283], [374, 296]]

    assert _direction(landmarks) == "center"


def test_landmark_label_order_does_not_change_the_result() -> None:
    landmarks = _projected_landmarks(0, 35).tolist()
    swapped = [landmarks[1], landmarks[0], landmarks[2], landmarks[4], landmarks[3]]

    assert estimate_head_pose(swapped, FRAME_WIDTH, FRAME_HEIGHT) == pytest.approx(
        estimate_head_pose(landmarks, FRAME_WIDTH, FRAME_HEIGHT)
    )


def test_direction_threshold_boundaries() -> None:
    assert classify_head_direction(0, 24.9) == ("center", False)
    assert classify_head_direction(0, 25.0) == ("right", True)
    assert classify_head_direction(0, -24.9) == ("center", False)
    assert classify_head_direction(0, -25.0) == ("left", True)
    assert classify_head_direction(19.9, 0) == ("center", False)
    assert classify_head_direction(20.0, 0) == ("down", True)
    assert classify_head_direction(-19.9, 0) == ("center", False)
    assert classify_head_direction(-20.0, 0) == ("up", True)
    # A large turn is reported before a tilt when both exceed their thresholds.
    assert classify_head_direction(30, -30) == ("left", True)
    assert classify_head_direction(None, 0) == ("unknown", False)
    assert classify_head_direction(0, None) == ("unknown", False)


@pytest.mark.parametrize(
    "landmarks",
    [
        [],
        [[1.0, 2.0]] * 4,
        [[100.0, 100.0]] * 5,  # every point identical
        [[300.0, 200.0], [302.0, 200.0], [301.0, 220.0], [290.0, 240.0], [310.0, 240.0]],  # eyes 2 px apart
        [[float("nan"), 0.0], [340.0, 200.0], [320.0, 240.0], [290.0, 270.0], [350.0, 270.0]],
        [[300.0, 200.0, 1.0], [340.0, 200.0], [320.0, 240.0], [290.0, 270.0], [350.0, 270.0]],
    ],
)
def test_invalid_landmarks_give_no_pose(landmarks) -> None:
    assert estimate_head_pose(landmarks, FRAME_WIDTH, FRAME_HEIGHT) is None


def test_detector_rows_with_missing_or_invalid_faces() -> None:
    assert analyze_detections(None, 320, 240) == FrameAnalysis(0, None, False)
    assert analyze_detections([], 320, 240) == FrameAnalysis(0, None, False)
    assert analyze_detections([_row(0, 0, 80, 90)] * 2, 320, 240) == FrameAnalysis(2, "unknown", False)
    # Too few values to hold the five landmarks.
    assert analyze_detections([[0.0, 0.0, 80.0, 90.0, 0.0, 0.0]], 320, 240) == FrameAnalysis(
        1, "unknown", False
    )
    # Landmarks that cannot produce a pose are reported as unknown, not as a direction.
    assert analyze_detections([_row(0, 0, 80, 90)], 320, 240) == FrameAnalysis(1, "unknown", False)
    # Boxes narrower than a real face are noise and are not counted.
    assert analyze_detections([_row(0, 0, MIN_FACE_WIDTH_PIXELS - 1, 20)], 320, 240) == FrameAnalysis(
        0, None, False
    )


def test_small_background_face_still_counts_as_a_second_face() -> None:
    candidate = _row(200, 100, 190, 260)
    background = _row(500, 120, 50, 60)
    result = analyze_detections([background, candidate], 640, 480)
    assert result.face_count == 2


def test_head_direction_comes_from_the_largest_face() -> None:
    seen: list[list[list[float]]] = []

    def pose(points, *_args):
        seen.append(points)
        return (0.0, 0.0)

    small = [500, 120, 50, 60, *([1.0] * 10), 0.8]
    large = [200, 100, 190, 260, *([2.0] * 10), 0.95]
    result = analyze_detections([small, large], 640, 480, pose_estimator=pose)
    assert result.head_direction == "center"
    assert seen == [[[2.0, 2.0]] * 5]


def test_detector_threshold_keeps_partly_hidden_faces() -> None:
    # A turned or partly hidden second person scored about 0.67 at the old
    # 320 px / 0.75 settings and about 0.85 at 640 px.
    assert FACE_SCORE_THRESHOLD <= 0.7


def test_frontal_detector_row_is_center_end_to_end() -> None:
    landmarks = _projected_landmarks()
    row = [200.0, 150.0, 240.0, 260.0, *landmarks.reshape(-1).tolist(), 0.95]

    assert analyze_detections([row], FRAME_WIDTH, FRAME_HEIGHT) == FrameAnalysis(1, "center", False)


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
