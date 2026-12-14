"""JWT creation and validation helpers."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from uuid import UUID, uuid4

import jwt
from backend.app.core.config import Settings


class InvalidTokenError(ValueError):
    """Raised when a bearer token is missing, malformed, or expired."""


class JWTNotConfiguredError(RuntimeError):
    """Raised when protected routes are used without a JWT secret."""


def _secret(settings: Settings) -> str:
    if settings.jwt_secret is None:
        raise JWTNotConfiguredError("JWT authentication is not configured")
    secret = settings.jwt_secret.get_secret_value()
    if not secret:
        raise JWTNotConfiguredError("JWT authentication is not configured")
    return secret


def create_access_token(settings: Settings, user_id: UUID) -> tuple[str, int]:
    """Create a signed access token and return its lifetime in seconds."""
    expires_minutes = settings.jwt_access_token_expire_minutes
    if expires_minutes < 1:
        raise JWTNotConfiguredError("Invalid JWT expiration configuration")
    now = datetime.now(UTC)
    expires = now + timedelta(minutes=expires_minutes)
    payload = {
        "sub": str(user_id),
        "iat": now,
        "exp": expires,
        "jti": str(uuid4()),
    }
    token = jwt.encode(payload, _secret(settings), algorithm=settings.jwt_algorithm)
    return token, expires_minutes * 60


def decode_access_token(settings: Settings, token: str) -> UUID:
    """Decode a bearer token and return the authenticated user UUID."""
    try:
        payload = jwt.decode(
            token,
            _secret(settings),
            algorithms=[settings.jwt_algorithm],
            options={"require": ["sub", "exp", "iat"]},
        )
        subject = payload.get("sub")
        if not isinstance(subject, str):
            raise InvalidTokenError("Token subject is missing")
        return UUID(subject)
    except jwt.PyJWTError as exc:
        raise InvalidTokenError("Invalid or expired access token") from exc
    except (TypeError, ValueError) as exc:
        raise InvalidTokenError("Invalid or expired access token") from exc
