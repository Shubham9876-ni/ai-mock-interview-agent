"""Registration, login, and current-user endpoints."""

from backend.app.auth.dependencies import get_current_user
from backend.app.auth.jwt import JWTNotConfiguredError, create_access_token
from backend.app.auth.passwords import hash_password, verify_password
from backend.app.db.session import get_db
from backend.app.models import User
from backend.app.schemas.auth import (
    LoginRequest,
    RegisterRequest,
    TokenResponse,
    UserProfileResponse,
)
from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

router = APIRouter(prefix="/auth", tags=["authentication"])


@router.post("/register", response_model=UserProfileResponse, status_code=201)
def register(request: Request, payload: RegisterRequest, session: Session = Depends(get_db)):
    """Register a new user with an Argon2 password hash."""
    email = str(payload.email).strip().lower()
    existing = session.scalar(select(User).where(User.email == email))
    if existing is not None:
        raise HTTPException(status_code=409, detail="Email address is already registered")

    user = User(
        name=payload.name.strip(),
        email=email,
        hashed_password=hash_password(payload.password),
    )
    session.add(user)
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail="Email address is already registered") from exc
    session.refresh(user)
    return user


@router.post("/login", response_model=TokenResponse)
def login(request: Request, payload: LoginRequest, session: Session = Depends(get_db)):
    """Verify credentials and return a signed bearer access token."""
    email = str(payload.email).strip().lower()
    user = session.scalar(select(User).where(User.email == email))
    if user is None or not verify_password(payload.password, user.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )

    settings = getattr(request.app.state, "settings", None)
    if settings is None:
        raise HTTPException(status_code=503, detail="Authentication is unavailable")
    try:
        token, expires_in = create_access_token(settings, user.id)
    except JWTNotConfiguredError as exc:
        raise HTTPException(status_code=503, detail="Authentication is unavailable") from exc
    return TokenResponse(access_token=token, expires_in=expires_in)


@router.get("/me", response_model=UserProfileResponse)
def get_me(current_user: User = Depends(get_current_user)):
    """Return the safe profile of the authenticated user."""
    return current_user
