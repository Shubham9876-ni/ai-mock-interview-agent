"""Authenticated webcam monitoring endpoints; frames are processed and discarded."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.auth.dependencies import get_current_user
from backend.app.core.config import Settings
from backend.app.db.session import get_db
from backend.app.models import InterviewSession, User, WebcamSession
from backend.app.vision.frame_analyzer import (
    MAX_FRAME_BYTES,
    FrameAnalysisError,
    VisionUnavailable,
    analyze_frame,
)
from backend.app.vision.session_service import (
    WebcamFrameRateLimited,
    WebcamInterviewClosed,
    WebcamInterviewNotFound,
    WebcamMonitoringStopped,
    WebcamSessionConflict,
    WebcamSessionNotFound,
    ensure_frame_allowed,
    monitoring_stats,
    record_frame,
    start_monitoring,
    stop_monitoring,
)

router = APIRouter(prefix="/interviews", tags=["webcam analytics"])


class WebcamStartRequest(BaseModel):
    """Client tab identifier used to prevent two active monitors per interview."""

    client_session_id: UUID


class WebcamStatsResponse(BaseModel):
    """Safe numerical summary; contains no image or video payload."""

    session_id: UUID
    interview_id: UUID
    status: str
    started_at: datetime | None
    stopped_at: datetime | None
    monitoring_duration_seconds: float
    face_detected_seconds: float
    no_face_seconds: float
    multiple_face_event_count: int
    multiple_face_event_timestamps: list[str]
    looking_away_duration_seconds: float
    looking_away_intervals: list[dict[str, object]]
    head_direction_counts: dict[str, int]
    face_count: int | None
    head_direction: str | None
    looking_away: bool
    last_sample_at: datetime | None


def _settings(request: Request) -> Settings:
    return request.app.state.settings


def _response(row, settings: Settings) -> WebcamStatsResponse:
    return WebcamStatsResponse(**monitoring_stats(row, settings=settings))


@router.post("/{interview_id}/webcam", response_model=WebcamStatsResponse, status_code=201)
def start_webcam_monitoring(
    interview_id: UUID,
    payload: WebcamStartRequest,
    request: Request,
    session: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> WebcamStatsResponse:
    """Start or recover this owner's optional monitoring session."""
    settings = _settings(request)
    try:
        row = start_monitoring(
            session,
            interview_id=interview_id,
            user_id=current_user.id,
            client_session_id=payload.client_session_id,
            settings=settings,
        )
    except WebcamInterviewNotFound as exc:
        raise HTTPException(status_code=404, detail="Interview was not found") from exc
    except WebcamInterviewClosed as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except WebcamSessionConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return _response(row, settings)


@router.get("/{interview_id}/webcam", response_model=WebcamStatsResponse)
def get_webcam_monitoring(
    interview_id: UUID,
    request: Request,
    session: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> WebcamStatsResponse:
    """Return the owner's aggregate monitoring state for an interview."""
    settings = _settings(request)
    row = session.scalar(
        select(WebcamSession)
        .join(InterviewSession, InterviewSession.id == WebcamSession.interview_id)
        .where(
            WebcamSession.interview_id == interview_id,
            InterviewSession.user_id == current_user.id,
        )
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Webcam session was not found")
    return _response(row, settings)


@router.post("/webcam/sessions/{session_id}/frames", response_model=WebcamStatsResponse)
async def submit_webcam_frame(
    session_id: UUID,
    request: Request,
    session: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> WebcamStatsResponse:
    """Analyze a single low-resolution JPEG and persist only its observations."""
    settings = _settings(request)
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "image/jpeg":
        raise HTTPException(status_code=415, detail="Webcam samples must use image/jpeg")
    content_length = request.headers.get("content-length")
    if content_length and content_length.isdigit() and int(content_length) > MAX_FRAME_BYTES:
        raise HTTPException(status_code=413, detail="Webcam sample exceeds the 512 KB limit")
    try:
        ensure_frame_allowed(
            session,
            session_id=session_id,
            user_id=current_user.id,
            settings=settings,
        )
    except WebcamSessionNotFound as exc:
        raise HTTPException(status_code=404, detail="Webcam session was not found") from exc
    except WebcamMonitoringStopped as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except WebcamFrameRateLimited as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    chunks: list[bytes] = []
    frame_size = 0
    async for chunk in request.stream():
        frame_size += len(chunk)
        if frame_size > MAX_FRAME_BYTES:
            raise HTTPException(status_code=413, detail="Webcam sample exceeds the 512 KB limit")
        chunks.append(chunk)
    jpeg = b"".join(chunks)
    try:
        analysis = await run_in_threadpool(
            analyze_frame,
            jpeg,
            yaw_threshold=settings.webcam_look_away_yaw_degrees,
            pitch_threshold=settings.webcam_look_away_pitch_degrees,
        )
        row = record_frame(
            session,
            session_id=session_id,
            user_id=current_user.id,
            analysis=analysis,
            settings=settings,
        )
    except FrameAnalysisError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except VisionUnavailable as exc:
        raise HTTPException(
            status_code=503,
            detail="Webcam analysis is unavailable. The voice interview can continue without it.",
        ) from exc
    except WebcamSessionNotFound as exc:
        raise HTTPException(status_code=404, detail="Webcam session was not found") from exc
    except WebcamMonitoringStopped as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except WebcamFrameRateLimited as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    return _response(row, settings)


@router.post("/webcam/sessions/{session_id}/stop", response_model=WebcamStatsResponse)
def stop_webcam_monitoring(
    session_id: UUID,
    request: Request,
    session: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> WebcamStatsResponse:
    """Stop monitoring and close any confirmed looking-away interval."""
    settings = _settings(request)
    try:
        row = stop_monitoring(
            session,
            session_id=session_id,
            user_id=current_user.id,
            settings=settings,
        )
    except WebcamSessionNotFound as exc:
        raise HTTPException(status_code=404, detail="Webcam session was not found") from exc
    return _response(row, settings)
