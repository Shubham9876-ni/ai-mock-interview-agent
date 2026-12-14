"""Authenticated interview voice-session and SmallWebRTC signaling endpoints."""

from __future__ import annotations

from dataclasses import asdict
from datetime import UTC, datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from pipecat.transports.smallwebrtc.request_handler import (
    IceCandidate,
    SmallWebRTCPatchRequest,
    SmallWebRTCRequest,
)
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from backend.app.auth.dependencies import get_current_user
from backend.app.db.session import get_db
from backend.app.interview.engine import end_interview
from backend.app.models import InterviewSession, User
from backend.app.voice.context import (
    VoiceInterviewNotFound,
    VoiceInterviewNotReady,
    load_voice_interview_context,
)
from backend.app.voice.pipeline import (
    VoiceProviderConfigurationError,
    validate_voice_provider_configuration,
)
from backend.app.voice.session_manager import VoiceSession, VoiceSessionManager

router = APIRouter(prefix="/voice/sessions", tags=["voice interviews"])


class VoiceSessionStartResponse(BaseModel):
    """Browser connection details for one authenticated voice session."""

    session_id: UUID
    interview_id: UUID
    status: str
    offer_url: str
    ice_servers: list[dict[str, Any]]


class VoiceSessionStatusResponse(BaseModel):
    """Safe public status for the current owner's voice session."""

    session_id: UUID
    interview_id: UUID
    status: str
    created_at: datetime | None
    connected: bool


class EndVoiceSessionRequest(BaseModel):
    """Requested final interview state when explicitly ending a live session."""

    model_config = ConfigDict(extra="forbid")
    status: Literal["completed", "cancelled"] = "completed"


class OfferRequest(BaseModel):
    """The SmallWebRTC SDP request shape used by Pipecat's installed transport."""

    model_config = ConfigDict(extra="forbid")
    sdp: str = Field(min_length=1, max_length=1_000_000)
    type: Literal["offer", "answer"]
    pc_id: str | None = None
    restart_pc: bool | None = None


class IceCandidateRequest(BaseModel):
    """A trickled ICE candidate in Pipecat SmallWebRTC's PATCH request shape."""

    model_config = ConfigDict(extra="forbid")
    candidate: str = ""
    sdp_mid: str | None = None
    sdp_mline_index: int | None = None


class IcePatchRequest(BaseModel):
    """ICE candidate batch associated with a negotiated peer connection."""

    model_config = ConfigDict(extra="forbid")
    pc_id: str = Field(min_length=1, max_length=200)
    candidates: list[IceCandidateRequest] = Field(max_length=128)


def _manager(request: Request) -> VoiceSessionManager:
    return request.app.state.voice_sessions


def _session_status(voice_session: VoiceSession) -> VoiceSessionStatusResponse:
    return VoiceSessionStatusResponse(
        session_id=voice_session.id,
        interview_id=voice_session.interview_id,
        status=voice_session.status,
        created_at=voice_session.created_at,
        connected=voice_session.status == "connected",
    )


def _mark_interview_started(session: Session, interview_id: UUID, user: User) -> None:
    interview = session.get(InterviewSession, interview_id)
    if interview is None or interview.user_id != user.id:
        raise VoiceInterviewNotFound("Interview was not found")
    if interview.interview_status not in {"created", "in_progress"}:
        raise VoiceInterviewNotReady("This interview is already closed")
    if interview.interview_status == "created":
        interview.interview_status = "in_progress"
        interview.started_at = datetime.now(UTC)
        interview.updated_at = datetime.now(UTC)
        session.commit()


def _complete_interview(
    session: Session, interview_id: UUID, user: User, final_status: str
) -> None:
    """Persist an explicit interview ending using the synchronous DB session."""
    try:
        end_interview(
            session,
            interview_id=interview_id,
            user_id=user.id,
            status=final_status,
        )
    except ValueError as exc:
        if isinstance(exc, VoiceInterviewNotFound):
            raise
        raise VoiceInterviewNotReady(str(exc)) from exc


def _verify_owned_interview(session: Session, voice_session: VoiceSession, user: User) -> None:
    """Recheck database ownership for every operation on an ephemeral voice session."""
    interview = session.get(InterviewSession, voice_session.interview_id)
    if interview is None or interview.user_id != user.id:
        raise VoiceInterviewNotFound("Interview was not found")


async def _require_owned_interview(
    session: Session, voice_session: VoiceSession, user: User
) -> None:
    try:
        await run_in_threadpool(_verify_owned_interview, session, voice_session, user)
    except VoiceInterviewNotFound as exc:
        raise HTTPException(status_code=404, detail="Interview was not found") from exc


@router.post("", response_model=VoiceSessionStartResponse, status_code=201)
async def start_voice_session(
    interview_id: UUID,
    request: Request,
    session: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> VoiceSessionStartResponse:
    """Reserve an owned interview and create its Pipecat voice session."""
    try:
        context = await run_in_threadpool(
            load_voice_interview_context,
            session,
            interview_id=interview_id,
            user=current_user,
        )
    except VoiceInterviewNotFound as exc:
        raise HTTPException(status_code=404, detail="Interview was not found") from exc
    except VoiceInterviewNotReady as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    manager = _manager(request)
    try:
        validate_voice_provider_configuration(request.app.state.settings)
    except VoiceProviderConfigurationError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    voice_session = await manager.create_session(
        interview_id=interview_id,
        owner_id=current_user.id,
        context=context,
    )
    try:
        await run_in_threadpool(_mark_interview_started, session, interview_id, current_user)
    except (VoiceInterviewNotFound, VoiceInterviewNotReady) as exc:
        await manager.end_session(voice_session, status="cancelled")
        status_code = 404 if isinstance(exc, VoiceInterviewNotFound) else 409
        raise HTTPException(status_code=status_code, detail=str(exc)) from exc
    except SQLAlchemyError:
        await manager.end_session(voice_session, status="cancelled")
        raise

    prefix = request.app.state.settings.api_v1_prefix
    return VoiceSessionStartResponse(
        session_id=voice_session.id,
        interview_id=interview_id,
        status=voice_session.status,
        offer_url=f"{prefix}/voice/sessions/{voice_session.id}/offer",
        ice_servers=[asdict(server) for server in request.app.state.settings.parsed_pipecat_ice_servers],
    )


@router.get("/{session_id}", response_model=VoiceSessionStatusResponse)
async def get_voice_session(
    session_id: UUID,
    request: Request,
    session: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> VoiceSessionStatusResponse:
    """Return voice state to the session owner only."""
    voice_session = _manager(request).get_owned_session(session_id, current_user.id)
    await _require_owned_interview(session, voice_session, current_user)
    return _session_status(voice_session)


@router.post("/{session_id}/offer")
async def negotiate_voice_session(
    session_id: UUID,
    payload: OfferRequest,
    request: Request,
    session: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> dict[str, str]:
    """Pass the browser SDP offer to Pipecat's SmallWebRTC request handler."""
    manager = _manager(request)
    voice_session = manager.get_owned_session(session_id, current_user.id)
    await _require_owned_interview(session, voice_session, current_user)
    return await manager.negotiate(
        voice_session,
        SmallWebRTCRequest(
            sdp=payload.sdp,
            type=payload.type,
            pc_id=payload.pc_id,
            restart_pc=payload.restart_pc,
        ),
    )


@router.patch("/{session_id}/offer", status_code=204)
async def add_voice_ice_candidates(
    session_id: UUID,
    payload: IcePatchRequest,
    request: Request,
    session: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> None:
    """Apply authenticated trickled ICE candidates for the current session."""
    manager = _manager(request)
    voice_session = manager.get_owned_session(session_id, current_user.id)
    await _require_owned_interview(session, voice_session, current_user)
    await manager.add_ice_candidates(
        voice_session,
        SmallWebRTCPatchRequest(
            pc_id=payload.pc_id,
            candidates=[
                IceCandidate(
                    candidate=item.candidate,
                    sdp_mid=item.sdp_mid,
                    sdp_mline_index=item.sdp_mline_index,
                )
                for item in payload.candidates
            ],
        ),
    )


@router.delete("/{session_id}", status_code=204)
async def discard_voice_session(
    session_id: UUID,
    request: Request,
    session: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> None:
    """Clean up a failed or abandoned voice connection without closing its interview."""
    manager = _manager(request)
    voice_session = manager.get_owned_session(session_id, current_user.id)
    await _require_owned_interview(session, voice_session, current_user)
    await manager.end_session(voice_session, status="disconnected")


@router.post("/{session_id}/end", response_model=VoiceSessionStatusResponse)
async def end_voice_session(
    session_id: UUID,
    payload: EndVoiceSessionRequest,
    request: Request,
    session: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> VoiceSessionStatusResponse:
    """Stop this owner's voice resources and persist explicit interview completion."""
    manager = _manager(request)
    voice_session = manager.get_owned_session(session_id, current_user.id)
    try:
        await run_in_threadpool(
            _complete_interview,
            session,
            voice_session.interview_id,
            current_user,
            payload.status,
        )
    except VoiceInterviewNotFound as exc:
        raise HTTPException(status_code=404, detail="Interview was not found") from exc
    except VoiceInterviewNotReady as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    await manager.end_session(voice_session, status=payload.status)
    return _session_status(voice_session)
