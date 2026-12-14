"""Reusable FastAPI authentication dependencies."""

from backend.app.auth.jwt import InvalidTokenError, JWTNotConfiguredError, decode_access_token
from backend.app.db.session import get_db
from backend.app.models import User
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.orm import Session

bearer_scheme = OAuth2PasswordBearer(tokenUrl="/api/auth/login")


def get_current_user(
    request: Request,
    token: str = Depends(bearer_scheme),
    session: Session = Depends(get_db),
) -> User:
    """Resolve and return the user identified by a valid bearer token."""
    settings = getattr(request.app.state, "settings", None)
    if settings is None:
        raise HTTPException(status_code=503, detail="Authentication is unavailable")
    try:
        user_id = decode_access_token(settings, token)
    except JWTNotConfiguredError as exc:
        raise HTTPException(status_code=503, detail="Authentication is unavailable") from exc
    except InvalidTokenError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired access token",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    user = session.get(User, user_id)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired access token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user
