"""Centralized, validated application configuration."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from aiortc.rtcconfiguration import RTCIceServer
from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_ROOT = Path(__file__).resolve().parents[2]
SERVER_ENV_FILE = BACKEND_ROOT.parent / "server" / ".env"


class Settings(BaseSettings):
    """Runtime settings loaded from environment, server/.env, and backend/.env."""

    model_config = SettingsConfigDict(
        # Keep provider credentials already maintained for the Pipecat bot
        # available to the API process; backend/.env takes precedence.
        env_file=(SERVER_ENV_FILE, BACKEND_ROOT / ".env"),
        env_file_encoding="utf-8",
        case_sensitive=False,
        env_ignore_empty=True,
        extra="ignore",
    )

    app_name: str = "AI Mock Interview Coach API"
    app_env: Literal["development", "test", "production"] = "development"
    api_v1_prefix: str = "/api"
    frontend_origin: str = "http://localhost:5173"
    frontend_additional_origins: str = ""

    groq_api_key: SecretStr | None = None
    groq_model: str = "openai/gpt-oss-20b"
    deepgram_api_key: SecretStr | None = None
    cartesia_api_key: SecretStr | None = None
    cartesia_voice_id: str | None = None
    # Deepgram endpointing (silence before Deepgram marks a final result).
    voice_endpointing_ms: int = Field(default=600, ge=300, le=1500)
    # VAD silence before Pipecat starts the end-of-answer wait below. 0.2 s is
    # Pipecat's recommended value for its STT latency defaults.
    voice_vad_stop_secs: float = Field(default=0.2, ge=0.1, le=1.0)
    # Silence after the candidate stops speaking before the answer counts as
    # finished and the interviewer replies.
    voice_turn_silence_secs: float = Field(default=2.0, ge=0.5, le=5.0)
    # Words the candidate must say while the bot is speaking to interrupt it.
    voice_interrupt_min_words: int = Field(default=3, ge=1, le=10)
    daily_api_key: SecretStr | None = None
    # JSON list of WebRTC ICE servers. TURN credentials should be short-lived.
    pipecat_ice_servers: str = "[]"

    # The database engine is initialized lazily when a database session is requested.
    database_url: str | None = None

    # Webcam frames are sampled, analyzed in memory, and immediately discarded.
    webcam_sample_interval_seconds: float = Field(default=1.0, gt=0, le=30)
    webcam_look_away_yaw_degrees: float = Field(default=25.0, gt=0, le=90)
    webcam_look_away_pitch_degrees: float = Field(default=20.0, gt=0, le=90)
    webcam_look_away_confirmation_seconds: float = Field(default=4.0, gt=0, le=60)
    webcam_look_away_cooldown_seconds: float = Field(default=5.0, ge=0, le=60)
    webcam_max_sample_gap_seconds: float = Field(default=6.0, gt=0, le=60)

    # JWT authentication settings. JWT_SECRET is required for protected API routes.
    jwt_secret: SecretStr | None = None
    jwt_algorithm: str = "HS256"
    jwt_access_token_expire_minutes: int = 30

    @field_validator(
        "groq_api_key",
        "deepgram_api_key",
        "cartesia_api_key",
        "daily_api_key",
        "jwt_secret",
        mode="before",
    )
    @classmethod
    def empty_secrets_are_unset(cls, value: object) -> object:
        """Treat blank example values as absent configuration."""
        return None if value == "" else value

    @field_validator("frontend_origin")
    @classmethod
    def validate_frontend_origin(cls, origin: str) -> str:
        """Require one explicit HTTP(S) origin without paths or credentials."""
        parsed = urlsplit(origin)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.netloc
            or parsed.hostname == "*"
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError(f"Invalid frontend origin: {origin}")
        return origin

    @field_validator("frontend_additional_origins")
    @classmethod
    def validate_additional_frontend_origins(cls, origins: str) -> str:
        """Validate every additional comma-separated origin during settings load."""
        for origin in origins.split(","):
            origin = origin.strip()
            if origin:
                cls.validate_frontend_origin(origin)
        return origins

    @property
    def cors_allowed_origins(self) -> list[str]:
        """Return explicitly configured frontend origins, without wildcard access."""
        origins = [self.frontend_origin]
        for origin in self.frontend_additional_origins.split(","):
            origin = origin.strip()
            if origin:
                origins.append(self.validate_frontend_origin(origin))
        return list(dict.fromkeys(origins))

    @property
    def parsed_pipecat_ice_servers(self) -> list[RTCIceServer]:
        """Parse and validate WebRTC ICE servers without echoing credentials."""
        try:
            raw_servers = json.loads(self.pipecat_ice_servers)
            if not isinstance(raw_servers, list):
                raise ValueError
            return [RTCIceServer(**server) for server in raw_servers]
        except (json.JSONDecodeError, TypeError, ValueError):
            raise ValueError("PIPECAT_ICE_SERVERS must be a JSON array of ICE server objects") from None

    @field_validator("api_v1_prefix")
    @classmethod
    def validate_api_prefix(cls, prefix: str) -> str:
        """Require an absolute API path without a trailing slash."""
        if not prefix.startswith("/") or prefix == "/" or prefix.endswith("/"):
            raise ValueError("API prefix must start with '/' and must not end with '/'")
        return prefix


@lru_cache
def get_settings() -> Settings:
    """Return the process-wide validated settings instance."""
    return Settings()
