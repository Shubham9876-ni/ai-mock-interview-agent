"""Authentication request and response schemas."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

EMAIL_PATTERN = r"^[^\s@]+@[^\s@]+\.[^\s@]+$"


class _EmailModelMixin:
    @field_validator("email", mode="before")
    @classmethod
    def validate_email(cls, value: object) -> str:
        email = str(value).strip().lower()
        if not __import__("re").fullmatch(EMAIL_PATTERN, email):
            raise ValueError("Invalid email address")
        return email


class RegisterRequest(BaseModel, _EmailModelMixin):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=200)
    email: str
    password: str = Field(min_length=8, max_length=128)


class LoginRequest(BaseModel, _EmailModelMixin):
    model_config = ConfigDict(extra="forbid")

    email: str
    password: str = Field(min_length=1, max_length=128)


class UserProfileResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    email: str
    created_at: datetime


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int
