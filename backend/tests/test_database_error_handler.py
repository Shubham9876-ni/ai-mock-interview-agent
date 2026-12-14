"""Focused tests for safe database failure diagnostics."""

import asyncio
import json
import logging

from fastapi import Request
from sqlalchemy.exc import OperationalError, SQLAlchemyError

from backend.app.core.config import Settings
from backend.app.db.session import DatabaseConfigurationError
from backend.app.main import create_app


def _request() -> Request:
    """Build a minimal request scope without starting the application."""
    return Request(
        {
            "type": "http",
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": "/api/auth/register",
            "raw_path": b"/api/auth/register",
            "query_string": b"",
            "headers": [],
            "server": ("testserver", 80),
            "client": ("testclient", 1234),
        }
    )


def test_database_handler_logs_exception_class_and_sqlstate_without_error_text(
    caplog,
) -> None:
    """SQLAlchemy/driver types and SQLSTATE are logged, but exception text is not."""
    application = create_app(Settings(_env_file=None))
    handler = application.exception_handlers[SQLAlchemyError]
    driver_exception = Exception("sensitive-driver-detail")
    driver_exception.sqlstate = "08006"
    exception = OperationalError("statement", {}, driver_exception)

    with caplog.at_level(logging.ERROR, logger="backend.app.main"):
        response = asyncio.run(handler(_request(), exception))

    assert response.status_code == 503
    assert json.loads(response.body) == {"detail": "Database is unavailable"}
    assert "exception=OperationalError" in caplog.text
    assert "driver_exception=Exception" in caplog.text
    assert "sqlstate=08006" in caplog.text
    assert "sensitive-driver-detail" not in caplog.text
    assert "statement" not in caplog.text


def test_database_handler_preserves_generic_response_without_sqlstate(caplog) -> None:
    """Configuration failures log their class and mark SQLSTATE unavailable."""
    application = create_app(Settings(_env_file=None))
    handler = application.exception_handlers[DatabaseConfigurationError]
    exception = DatabaseConfigurationError("configuration details must stay private")

    with caplog.at_level(logging.ERROR, logger="backend.app.main"):
        response = asyncio.run(handler(_request(), exception))

    assert response.status_code == 503
    assert json.loads(response.body) == {"detail": "Database is unavailable"}
    assert "exception=DatabaseConfigurationError" in caplog.text
    assert "sqlstate=unavailable" in caplog.text
    assert "configuration details must stay private" not in caplog.text
