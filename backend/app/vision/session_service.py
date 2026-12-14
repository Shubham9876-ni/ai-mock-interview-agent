"""Own webcam monitoring state and persist privacy-minimized aggregates."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.app.core.config import Settings, get_settings
from backend.app.models import InterviewSession, WebcamSession
from backend.app.vision.frame_analyzer import FrameAnalysis


class WebcamInterviewNotFound(ValueError):
    """The interview is missing or is not owned by the authenticated user."""


class WebcamSessionNotFound(ValueError):
    """The webcam monitoring session is unavailable to this user."""


class WebcamInterviewClosed(ValueError):
    """Webcam monitoring cannot be used after an interview is closed."""


class WebcamSessionConflict(ValueError):
    """Another client already owns active monitoring for this interview."""


class WebcamMonitoringStopped(ValueError):
    """No active monitoring is available to receive a frame."""


class WebcamFrameRateLimited(ValueError):
    """The frame was submitted before the configured sampling interval."""


def ensure_frame_allowed(
    session: Session,
    *,
    session_id: UUID,
    user_id: UUID,
    settings: Settings,
    now: datetime | None = None,
) -> None:
    """Reject unauthorized, stopped, or too-frequent samples before CV work starts."""
    row = _owned_monitoring_session(session, session_id, user_id)
    if row.status != "active":
        raise WebcamMonitoringStopped("Webcam monitoring is not active")
    previous_sample = _utc(row.last_sample_at)
    if previous_sample is not None:
        timestamp = now or datetime.now(UTC)
        gap = max(0.0, (timestamp - previous_sample).total_seconds())
        if gap < max(0.5, settings.webcam_sample_interval_seconds * 0.5):
            raise WebcamFrameRateLimited("Wait for the next webcam sample interval")


def _utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _owned_interview(session: Session, interview_id: UUID, user_id: UUID) -> InterviewSession:
    interview = session.scalar(
        select(InterviewSession).where(
            InterviewSession.id == interview_id,
            InterviewSession.user_id == user_id,
        )
    )
    if interview is None:
        raise WebcamInterviewNotFound("Interview was not found")
    return interview


def _owned_monitoring_session(
    session: Session, session_id: UUID, user_id: UUID, *, lock: bool = False
) -> WebcamSession:
    statement = (
        select(WebcamSession)
        .join(InterviewSession, InterviewSession.id == WebcamSession.interview_id)
        .where(WebcamSession.id == session_id, InterviewSession.user_id == user_id)
    )
    if lock:
        statement = statement.with_for_update()
    row = session.scalar(statement)
    if row is None:
        raise WebcamSessionNotFound("Webcam session was not found")
    return row


def _close_looking_away(row: WebcamSession, ended_at: datetime, cooldown_seconds: float) -> None:
    start = _utc(row.looking_away_started_at)
    if start is None:
        return
    duration = max(0.0, (ended_at - start).total_seconds())
    interval = {
        "started_at": start.isoformat(),
        "ended_at": ended_at.isoformat(),
        "duration_seconds": round(duration, 2),
    }
    row.looking_away_intervals = [*row.looking_away_intervals, interval]
    row.looking_away_started_at = None
    row.away_cooldown_until = ended_at + timedelta(seconds=cooldown_seconds)


def _account_until(
    row: WebcamSession,
    now: datetime,
    max_gap: float,
    cooldown_seconds: float,
) -> float:
    """Accrue time since the previous sample, clamping gaps without observation."""
    previous = _utc(row.last_sample_at) or _utc(row.monitoring_started_at)
    if previous is None:
        return 0.0
    gap = max(0.0, (now - previous).total_seconds())
    elapsed = min(gap, max_gap)
    row.monitoring_seconds += elapsed
    if row.last_face_count == 0:
        row.no_face_seconds += elapsed
    elif row.last_face_count is not None:
        row.face_detected_seconds += elapsed
    if row.looking_away_started_at is not None:
        row.looking_away_seconds += elapsed
    if gap > max_gap:
        if row.looking_away_started_at is not None:
            _close_looking_away(row, previous + timedelta(seconds=max_gap), cooldown_seconds)
        row.away_candidate_at = None
    return gap


def _stop_row(row: WebcamSession, now: datetime, settings: Settings) -> None:
    if row.status != "active":
        return
    _account_until(
        row,
        now,
        settings.webcam_max_sample_gap_seconds,
        settings.webcam_look_away_cooldown_seconds,
    )
    _close_looking_away(row, now, settings.webcam_look_away_cooldown_seconds)
    row.away_candidate_at = None
    row.status = "stopped"
    row.monitoring_started_at = None
    row.stopped_at = now
    row.updated_at = now


def start_monitoring(
    session: Session,
    *,
    interview_id: UUID,
    user_id: UUID,
    client_session_id: UUID,
    settings: Settings,
    now: datetime | None = None,
) -> WebcamSession:
    """Create or resume the sole webcam session associated with an owned interview."""
    timestamp = now or datetime.now(UTC)
    interview = _owned_interview(session, interview_id, user_id)
    if interview.interview_status not in {"created", "in_progress"}:
        raise WebcamInterviewClosed("Webcam monitoring is unavailable for a closed interview")
    row = session.scalar(
        select(WebcamSession)
        .where(WebcamSession.interview_id == interview_id)
        .with_for_update()
    )
    if row is None:
        row = WebcamSession(
            interview_id=interview_id,
            client_session_id=client_session_id,
            status="active",
            started_at=timestamp,
            monitoring_started_at=timestamp,
            updated_at=timestamp,
        )
        session.add(row)
    else:
        if row.status == "active" and row.client_session_id != client_session_id:
            last_observed = _utc(row.last_sample_at) or _utc(row.monitoring_started_at)
            stale_after = settings.webcam_max_sample_gap_seconds * 2
            if last_observed is None or (timestamp - last_observed).total_seconds() <= stale_after:
                raise WebcamSessionConflict("Webcam monitoring is already active for this interview")
            _stop_row(row, timestamp, settings)
        if row.status == "active":
            # Treat a repeated start from the same tab as reconnect recovery. Account the
            # last observed interval, then begin a fresh segment with no guessed gap.
            _account_until(
                row,
                timestamp,
                settings.webcam_max_sample_gap_seconds,
                settings.webcam_look_away_cooldown_seconds,
            )
            _close_looking_away(row, timestamp, settings.webcam_look_away_cooldown_seconds)
        row.client_session_id = client_session_id
        row.status = "active"
        row.started_at = _utc(row.started_at) or timestamp
        row.monitoring_started_at = timestamp
        row.stopped_at = None
        row.last_sample_at = None
        row.last_face_count = None
        row.last_head_direction = None
        row.away_candidate_at = None
        row.updated_at = timestamp
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        row = session.scalar(
            select(WebcamSession).where(WebcamSession.interview_id == interview_id)
        )
        if row is None:
            raise
        if row.status == "active" and row.client_session_id != client_session_id:
            raise WebcamSessionConflict("Webcam monitoring is already active for this interview") from None
        return row
    session.refresh(row)
    return row


def record_frame(
    session: Session,
    *,
    session_id: UUID,
    user_id: UUID,
    analysis: FrameAnalysis,
    settings: Settings,
    now: datetime | None = None,
) -> WebcamSession:
    """Persist one sampled observation and aggregate durations from the last sample."""
    timestamp = now or datetime.now(UTC)
    row = _owned_monitoring_session(session, session_id, user_id, lock=True)
    if row.status != "active":
        raise WebcamMonitoringStopped("Webcam monitoring is not active")
    previous_sample = _utc(row.last_sample_at)
    if previous_sample is not None:
        gap = max(0.0, (timestamp - previous_sample).total_seconds())
        minimum_interval = max(0.5, settings.webcam_sample_interval_seconds * 0.5)
        if gap < minimum_interval:
            raise WebcamFrameRateLimited("Wait for the next webcam sample interval")
    if previous_sample is not None or row.monitoring_started_at is not None:
        _account_until(
            row,
            timestamp,
            settings.webcam_max_sample_gap_seconds,
            settings.webcam_look_away_cooldown_seconds,
        )

    previous_faces = row.last_face_count
    if analysis.face_count >= 2 and (previous_faces is None or previous_faces < 2):
        row.multiple_face_event_count += 1
        row.multiple_face_event_timestamps = [
            *row.multiple_face_event_timestamps,
            timestamp.isoformat(),
        ]

    if analysis.head_direction:
        counts = dict(row.head_direction_counts)
        counts[analysis.head_direction] = counts.get(analysis.head_direction, 0) + 1
        row.head_direction_counts = counts
    row.last_face_count = analysis.face_count
    row.last_head_direction = analysis.head_direction

    cooldown_until = _utc(row.away_cooldown_until)
    cooling_down = cooldown_until is not None and timestamp < cooldown_until
    if analysis.looking_away and analysis.face_count == 1 and not cooling_down:
        if row.away_candidate_at is None:
            row.away_candidate_at = timestamp
        elif row.looking_away_started_at is None:
            candidate = _utc(row.away_candidate_at) or timestamp
            away_duration = (timestamp - candidate).total_seconds()
            if away_duration >= settings.webcam_look_away_confirmation_seconds:
                row.looking_away_started_at = candidate
                row.looking_away_seconds += away_duration
    else:
        _close_looking_away(row, timestamp, settings.webcam_look_away_cooldown_seconds)
        row.away_candidate_at = None

    row.last_sample_at = timestamp
    row.updated_at = timestamp
    session.commit()
    session.refresh(row)
    return row


def stop_monitoring(
    session: Session,
    *,
    session_id: UUID,
    user_id: UUID,
    settings: Settings,
    now: datetime | None = None,
) -> WebcamSession:
    """Stop an owned monitoring session and finalize its active event interval."""
    row = _owned_monitoring_session(session, session_id, user_id, lock=True)
    _stop_row(row, now or datetime.now(UTC), settings)
    session.commit()
    session.refresh(row)
    return row


def stop_for_interview(
    session: Session, *, interview_id: UUID, now: datetime | None = None
) -> None:
    """Stop monitoring as part of interview completion, cancellation, or deletion."""
    row = session.scalar(
        select(WebcamSession).where(WebcamSession.interview_id == interview_id).with_for_update()
    )
    if row is None:
        return
    _stop_row(row, now or datetime.now(UTC), get_settings())


def monitoring_stats(
    row: WebcamSession,
    *,
    settings: Settings,
    now: datetime | None = None,
) -> dict[str, object]:
    """Build safe session statistics, including bounded current-session durations."""
    timestamp = now or datetime.now(UTC)
    monitoring = row.monitoring_seconds
    face_seconds = row.face_detected_seconds
    no_face_seconds = row.no_face_seconds
    looking_seconds = row.looking_away_seconds
    previous = _utc(row.last_sample_at) or _utc(row.monitoring_started_at)
    active_away = row.looking_away_started_at is not None
    looking_away = active_away
    if row.status == "active" and previous is not None:
        elapsed = min(
            max(0.0, (timestamp - previous).total_seconds()),
            settings.webcam_max_sample_gap_seconds,
        )
        monitoring += elapsed
        if row.last_face_count == 0:
            no_face_seconds += elapsed
        elif row.last_face_count is not None:
            face_seconds += elapsed
        if active_away:
            looking_seconds += elapsed
    return {
        "session_id": row.id,
        "interview_id": row.interview_id,
        "status": row.status,
        "started_at": _utc(row.started_at),
        "stopped_at": _utc(row.stopped_at),
        "monitoring_duration_seconds": round(monitoring, 2),
        "face_detected_seconds": round(face_seconds, 2),
        "no_face_seconds": round(no_face_seconds, 2),
        "multiple_face_event_count": row.multiple_face_event_count,
        "multiple_face_event_timestamps": row.multiple_face_event_timestamps,
        "looking_away_duration_seconds": round(looking_seconds, 2),
        "looking_away_intervals": row.looking_away_intervals,
        "head_direction_counts": row.head_direction_counts,
        "face_count": row.last_face_count,
        "head_direction": row.last_head_direction,
        "looking_away": looking_away,
        "last_sample_at": _utc(row.last_sample_at),
    }
