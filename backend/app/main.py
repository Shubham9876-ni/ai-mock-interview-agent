"""FastAPI application entry point for the backend foundation."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError

from backend.app.api.routes.auth import router as auth_router
from backend.app.api.routes.documents import router as documents_router
from backend.app.api.routes.health import router as health_router
from backend.app.api.routes.interviews import router as interviews_router
from backend.app.api.routes.voice import router as voice_router
from backend.app.api.routes.webcam import router as webcam_router
from backend.app.core.config import Settings, get_settings
from backend.app.db.session import DatabaseConfigurationError, dispose_engine
from backend.app.voice.session_manager import VoiceSessionManager

logger = logging.getLogger(__name__)


def _validate_production_settings(settings: Settings) -> None:
    """Fail fast on missing production database or predictable JWT configuration."""
    if settings.app_env != "production":
        return

    if not settings.database_url:
        raise RuntimeError("DATABASE_URL must be configured in production")
    try:
        database_driver = make_url(settings.database_url).drivername
    except Exception:
        raise RuntimeError("DATABASE_URL is invalid") from None
    if database_driver != "postgresql+psycopg":
        raise RuntimeError("Production DATABASE_URL must use PostgreSQL with Psycopg 3")

    jwt_secret = settings.jwt_secret.get_secret_value() if settings.jwt_secret else ""
    if len(jwt_secret) < 32 or jwt_secret.casefold().startswith("replace-with"):
        raise RuntimeError("JWT_SECRET must be a unique random value of at least 32 characters")


@asynccontextmanager
async def lifespan(application: FastAPI) -> AsyncIterator[None]:
    """Mark the API ready during its lifespan; resource hooks can be added later."""
    application.state.ready = True
    try:
        yield
    finally:
        try:
            await application.state.voice_sessions.shutdown()
        finally:
            try:
                dispose_engine()
            finally:
                application.state.ready = False


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build the API with validated settings and the configured middleware."""
    settings = settings or get_settings()
    _validate_production_settings(settings)
    application = FastAPI(
        title=settings.app_name,
        version="0.1.0",
        lifespan=lifespan,
    )
    application.state.settings = settings
    application.state.voice_sessions = VoiceSessionManager(settings)
    application.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_allowed_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type"],
    )
    application.include_router(health_router, prefix=settings.api_v1_prefix)
    application.include_router(documents_router, prefix=settings.api_v1_prefix)
    application.include_router(interviews_router, prefix=settings.api_v1_prefix)
    application.include_router(auth_router, prefix=settings.api_v1_prefix)
    application.include_router(voice_router, prefix=settings.api_v1_prefix)
    application.include_router(webcam_router, prefix=settings.api_v1_prefix)

    @application.exception_handler(Exception)
    async def unhandled_exception_handler(
        request: Request, exception: Exception
    ) -> JSONResponse:
        """Log unexpected failures and return a non-sensitive error response."""
        logger.exception("Unhandled API error for %s %s", request.method, request.url.path)
        return JSONResponse(
            status_code=500,
            content={"detail": "Internal server error"},
        )

    @application.exception_handler(DatabaseConfigurationError)
    @application.exception_handler(SQLAlchemyError)
    async def database_error_handler(
        request: Request, exception: Exception
    ) -> JSONResponse:
        """Log safe database diagnostics and return a generic error response."""
        driver_exception = getattr(exception, "orig", None)
        sqlstate = (
            getattr(driver_exception, "sqlstate", None)
            or getattr(driver_exception, "pgcode", None)
            or getattr(exception, "sqlstate", None)
            or getattr(exception, "pgcode", None)
        )
        logger.error(
            "Database request failed for %s %s "
            "(exception=%s, driver_exception=%s, sqlstate=%s)",
            request.method,
            request.url.path,
            type(exception).__name__,
            type(driver_exception).__name__ if driver_exception is not None else "unavailable",
            sqlstate or "unavailable",
        )
        return JSONResponse(
            status_code=503,
            content={"detail": "Database is unavailable"},
        )

    return application


app = create_app()
