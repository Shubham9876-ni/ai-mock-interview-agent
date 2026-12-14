"""Synchronous SQLAlchemy engine and request-scoped session dependency."""

from __future__ import annotations

from collections.abc import Generator
from threading import Lock

from backend.app.core.config import get_settings
from sqlalchemy import Engine, create_engine, event
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError, SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool


class DatabaseConfigurationError(RuntimeError):
    """Raised when database settings are missing or unsupported."""


_engine: Engine | None = None
_engine_url: str | None = None
_engine_lock = Lock()

SessionLocal = sessionmaker(autoflush=False, autocommit=False, expire_on_commit=False)


def create_database_engine(database_url: str) -> Engine:
    """Create an engine for PostgreSQL/Psycopg 3 or an isolated SQLite database."""
    if not database_url:
        raise DatabaseConfigurationError("DATABASE_URL is required for database access")
    try:
        url = make_url(database_url)
    except ArgumentError:
        raise DatabaseConfigurationError("DATABASE_URL is invalid") from None

    if url.drivername != "postgresql+psycopg" and url.get_backend_name() != "sqlite":
        raise DatabaseConfigurationError(
            "DATABASE_URL must use postgresql+psycopg or sqlite"
        )

    engine_options: dict[str, object] = {"pool_pre_ping": True}
    if url.get_backend_name() == "sqlite":
        engine_options["connect_args"] = {"check_same_thread": False}
        if url.database in {None, "", ":memory:"}:
            engine_options["poolclass"] = StaticPool

    try:
        database_engine = create_engine(url, **engine_options)
    except SQLAlchemyError:
        raise DatabaseConfigurationError("Could not configure database engine") from None

    if url.get_backend_name() == "sqlite":

        @event.listens_for(database_engine, "connect")
        def enable_sqlite_foreign_keys(connection, _record) -> None:
            """Enable SQLite FK enforcement to match PostgreSQL test behavior."""
            cursor = connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

    return database_engine


def get_engine() -> Engine:
    """Return the lazily initialized engine without exposing the connection URL."""
    global _engine, _engine_url

    database_url = get_settings().database_url
    if not database_url:
        raise DatabaseConfigurationError("DATABASE_URL is required for database access")

    with _engine_lock:
        if _engine is None or _engine_url != database_url:
            if _engine is not None:
                _engine.dispose()
            _engine = create_database_engine(database_url)
            _engine_url = database_url
        return _engine


def dispose_engine() -> None:
    """Dispose of the process engine and release pooled connections."""
    global _engine, _engine_url

    with _engine_lock:
        if _engine is not None:
            _engine.dispose()
        _engine = None
        _engine_url = None


def get_db() -> Generator[Session, None, None]:
    """Yield a request-scoped session and always close it after the request."""
    session: Session | None = None
    try:
        session = SessionLocal(bind=get_engine())
        yield session
    except SQLAlchemyError:
        if session is not None:
            session.rollback()
        raise
    finally:
        if session is not None:
            session.close()


def get_optional_db() -> Generator[Session | None, None, None]:
    """Yield a session when configured, allowing non-persistent flows without a DB."""
    if not get_settings().database_url:
        yield None
        return
    yield from get_db()
