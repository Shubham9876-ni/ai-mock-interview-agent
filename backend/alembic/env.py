"""Alembic environment using application settings and the central model registry."""

from __future__ import annotations

from alembic import context
from sqlalchemy import pool

from backend.app import models as _models  # noqa: F401 - registers mapped tables
from backend.app.core.config import get_settings
from backend.app.db.base import Base
from backend.app.db.session import create_database_engine

config = context.config
target_metadata = Base.metadata


def database_url() -> str:
    """Read the URL from centralized settings without logging or echoing it."""
    url = get_settings().database_url
    if not url:
        raise RuntimeError("DATABASE_URL must be configured before running Alembic")
    return url


def run_migrations_offline() -> None:
    """Configure SQL generation without opening a database connection."""
    context.configure(
        url=database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations on a short-lived, pre-pinged SQLAlchemy connection."""
    connectable = create_database_engine(database_url())
    try:
        with connectable.connect() as connection:
            context.configure(
                connection=connection,
                target_metadata=target_metadata,
                compare_type=True,
            )
            with context.begin_transaction():
                context.run_migrations()
    finally:
        connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
