"""Manage authenticated interview voice sessions and their Pipecat resources."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import UTC, datetime
from uuid import UUID, uuid4

from fastapi import HTTPException
from pipecat.transports.smallwebrtc.connection import SmallWebRTCConnection
from pipecat.transports.smallwebrtc.request_handler import (
    ConnectionMode,
    SmallWebRTCPatchRequest,
    SmallWebRTCRequest,
    SmallWebRTCRequestHandler,
)

from backend.app.core.config import Settings
from backend.app.voice.context import VoiceInterviewContext
from backend.app.voice.pipeline import (
    PipelineRuntime,
    VoiceProviderConfigurationError,
    start_interview_pipeline,
)

ACTIVE_SESSION_STATES = {"starting", "connecting", "connected"}


@dataclass
class VoiceSession:
    """An ephemeral voice session scoped to one authenticated interview owner."""

    id: UUID
    interview_id: UUID
    owner_id: UUID
    context: VoiceInterviewContext
    status: str = "starting"
    created_at: datetime | None = None
    pc_id: str | None = None
    connection: SmallWebRTCConnection | None = None
    runtime: PipelineRuntime | None = None
    failure_reason: str | None = None
    final_interview_status: str | None = None
    negotiation_lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)


class VoiceSessionManager:
    """Keep one active SmallWebRTC worker per interview in this API process."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.request_handler = SmallWebRTCRequestHandler(
            ice_servers=settings.parsed_pipecat_ice_servers,
            connection_mode=ConnectionMode.MULTIPLE
        )
        self.sessions: dict[UUID, VoiceSession] = {}
        self.active_interviews: dict[UUID, UUID] = {}
        self.pc_sessions: dict[str, UUID] = {}
        self._lock = asyncio.Lock()

    async def create_session(
        self, *, interview_id: UUID, owner_id: UUID, context: VoiceInterviewContext
    ) -> VoiceSession:
        """Reserve a new session after checking this process has no active duplicate."""
        async with self._lock:
            active_id = self.active_interviews.get(interview_id)
            active = self.sessions.get(active_id) if active_id else None
            if active is not None and active.status in ACTIVE_SESSION_STATES:
                raise HTTPException(status_code=409, detail="A voice session is already active")
            voice_session = VoiceSession(
                id=uuid4(),
                interview_id=interview_id,
                owner_id=owner_id,
                context=context,
                created_at=datetime.now(UTC),
            )
            self.sessions[voice_session.id] = voice_session
            self.active_interviews[interview_id] = voice_session.id
            return voice_session

    def get_owned_session(self, session_id: UUID, owner_id: UUID) -> VoiceSession:
        """Return a session only to its authenticated owner."""
        voice_session = self.sessions.get(session_id)
        if voice_session is None or voice_session.owner_id != owner_id:
            raise HTTPException(status_code=404, detail="Voice session was not found")
        return voice_session

    async def negotiate(
        self,
        voice_session: VoiceSession,
        request: SmallWebRTCRequest,
    ) -> dict[str, str]:
        """Run Pipecat's installed SmallWebRTC offer/answer protocol for this session."""
        async with voice_session.negotiation_lock:
            return await self._negotiate_locked(voice_session, request)

    async def _negotiate_locked(
        self,
        voice_session: VoiceSession,
        request: SmallWebRTCRequest,
    ) -> dict[str, str]:
        """Serialize offer and renegotiation requests for one session."""
        if voice_session.status not in ACTIVE_SESSION_STATES:
            raise HTTPException(status_code=409, detail="Voice session is no longer active")
        if request.pc_id:
            if voice_session.pc_id != request.pc_id:
                raise HTTPException(status_code=404, detail="Peer connection was not found")
        elif voice_session.pc_id is not None:
            raise HTTPException(status_code=409, detail="Reconnect using the active peer connection")

        voice_session.status = "connecting"

        async def on_connection(connection: SmallWebRTCConnection) -> None:
            if voice_session.connection is not None and voice_session.connection is not connection:
                raise HTTPException(status_code=409, detail="Voice session already has a peer connection")
            voice_session.connection = connection
            voice_session.pc_id = connection.pc_id
            self.pc_sessions[connection.pc_id] = voice_session.id
            try:
                voice_session.runtime = await start_interview_pipeline(
                    connection=connection,
                    context=voice_session.context,
                    settings=self.settings,
                    on_connected=lambda: self.mark_connected(voice_session),
                    on_disconnected=lambda: self.mark_disconnected(voice_session),
                )
            except VoiceProviderConfigurationError as exc:
                voice_session.status = "failed"
                voice_session.failure_reason = str(exc)
                self._release_active(voice_session)
                raise

        try:
            answer = await self.request_handler.handle_web_request(request, on_connection)
        except HTTPException:
            raise
        except Exception as exc:
            voice_session.status = "failed"
            self._release_active(voice_session)
            raise HTTPException(status_code=400, detail="WebRTC signaling failed") from exc

        if answer is None or voice_session.connection is None or voice_session.runtime is None:
            voice_session.status = "failed"
            self._release_active(voice_session)
            if voice_session.connection is not None:
                await voice_session.connection.disconnect()
            raise HTTPException(status_code=503, detail="Voice pipeline could not be started")
        voice_session.pc_id = answer["pc_id"]
        self.pc_sessions[voice_session.pc_id] = voice_session.id
        return answer

    async def add_ice_candidates(
        self, voice_session: VoiceSession, request: SmallWebRTCPatchRequest
    ) -> None:
        """Accept trickled ICE only for the peer connection owned by this session."""
        if (
            voice_session.status not in ACTIVE_SESSION_STATES
            or not voice_session.pc_id
            or voice_session.pc_id != request.pc_id
            or self.pc_sessions.get(request.pc_id) != voice_session.id
        ):
            raise HTTPException(status_code=404, detail="Peer connection was not found")
        await self.request_handler.handle_patch_request(request)

    async def mark_connected(self, voice_session: VoiceSession) -> None:
        """Record successful WebRTC transport connection."""
        async with self._lock:
            if voice_session.status in ACTIVE_SESSION_STATES:
                voice_session.status = "connected"

    async def mark_disconnected(self, voice_session: VoiceSession) -> None:
        """Release an unexpectedly disconnected session without closing its interview."""
        async with self._lock:
            if voice_session.status != "ended":
                voice_session.status = "disconnected"
                self._release_active(voice_session)
            if voice_session.pc_id:
                self.pc_sessions.pop(voice_session.pc_id, None)

    async def end_session(self, voice_session: VoiceSession, *, status: str) -> None:
        """Stop one pipeline and close its peer connection without affecting others."""
        async with voice_session.negotiation_lock:
            await self._end_session_locked(voice_session, status=status)

    async def _end_session_locked(self, voice_session: VoiceSession, *, status: str) -> None:
        """Stop one session after any in-flight SDP request has finished."""
        async with self._lock:
            if voice_session.status == "ended":
                return
            voice_session.status = "ended"
            self._release_active(voice_session)
            runtime = voice_session.runtime
            connection = voice_session.connection
        if runtime is not None:
            await runtime.runner.cancel()
        if connection is not None:
            await connection.disconnect()
        if runtime is not None and runtime.task is not asyncio.current_task():
            done, _pending = await asyncio.wait({runtime.task}, timeout=5)
            if not done:
                runtime.task.cancel()
            elif not runtime.task.cancelled():
                runtime.task.exception()
        voice_session.final_interview_status = status
        if voice_session.pc_id:
            self.pc_sessions.pop(voice_session.pc_id, None)

    def _release_active(self, voice_session: VoiceSession) -> None:
        """Remove the active interview reservation only when it points to this session."""
        if self.active_interviews.get(voice_session.interview_id) == voice_session.id:
            self.active_interviews.pop(voice_session.interview_id, None)

    async def shutdown(self) -> None:
        """Stop all active pipelines and close all remaining peer connections."""
        active = [session for session in self.sessions.values() if session.status in ACTIVE_SESSION_STATES]
        await asyncio.gather(
            *(self.end_session(session, status="cancelled") for session in active),
            return_exceptions=True,
        )
        await self.request_handler.close()
