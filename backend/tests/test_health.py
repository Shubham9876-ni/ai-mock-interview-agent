"""Tests for the FastAPI health endpoint, settings, and CORS policy."""

import pytest
from fastapi.middleware.cors import CORSMiddleware
from fastapi.testclient import TestClient
from pydantic import ValidationError

from backend.app.core.config import Settings
from backend.app.main import create_app


def test_application_startup_and_shutdown() -> None:
    """The app lifespan marks the service ready and clears it on shutdown."""
    application = create_app(Settings(_env_file=None))

    with TestClient(application):
        assert application.state.ready is True

    assert application.state.ready is False


def test_health_endpoint_returns_service_identity() -> None:
    """Health reports status and the configured application name."""
    settings = Settings(_env_file=None)
    application = create_app(settings)

    with TestClient(application) as client:
        response = client.get("/api/health")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "service": "AI Mock Interview Coach API",
    }
    assert application.title == settings.app_name
    assert application.version == "0.1.0"


def test_configuration_loads_environment_file_and_environment_override(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Settings load the configured variables and process env takes precedence."""
    env_file = tmp_path / ".env"
    env_file.write_text(
        'APP_NAME="Backend from file"\n'
        "APP_ENV=test\n"
        "API_V1_PREFIX=/v1\n"
        "FRONTEND_ORIGIN=https://frontend.example.test\n"
        "DATABASE_URL=postgresql+psycopg://localhost/test_db\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("APP_NAME", "Backend from environment")
    monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.delenv("API_V1_PREFIX", raising=False)
    monkeypatch.delenv("FRONTEND_ORIGIN", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)

    settings = Settings(_env_file=env_file)

    assert settings.app_name == "Backend from environment"
    assert settings.app_env == "test"
    assert settings.api_v1_prefix == "/v1"
    assert settings.frontend_origin == "https://frontend.example.test"
    assert settings.database_url == "postgresql+psycopg://localhost/test_db"


@pytest.mark.parametrize(
    ("setting", "value"),
    [
        ("APP_ENV", "staging"),
        ("FRONTEND_ORIGIN", "file://localhost"),
        ("FRONTEND_ORIGIN", "https://example.test/path"),
        ("API_V1_PREFIX", "api"),
        ("API_V1_PREFIX", "/api/"),
    ],
)
def test_invalid_configuration_is_rejected(
    setting: str, value: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Invalid environment, prefix, and frontend origin fail validation."""
    monkeypatch.setenv(setting, value)

    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_cors_allows_configured_frontend_origin_only() -> None:
    """CORS accepts explicit frontend origins and rejects unknown origins."""
    settings = Settings(
        _env_file=None,
        frontend_origin="http://localhost:5173",
        frontend_additional_origins="http://172.18.0.1:5173",
    )
    application = create_app(settings)
    cors_layer = next(
        layer for layer in application.user_middleware if layer.cls is CORSMiddleware
    )
    assert cors_layer.kwargs["allow_origins"] == [
        "http://localhost:5173",
        "http://172.18.0.1:5173",
    ]

    with TestClient(application) as client:
        allowed = client.options(
            "/api/health",
            headers={
                "Origin": "http://localhost:5173",
                "Access-Control-Request-Method": "GET",
            },
        )
        denied = client.options(
            "/api/health",
            headers={
                "Origin": "http://localhost:3000",
                "Access-Control-Request-Method": "GET",
            },
        )
        additional = client.options(
            "/api/health",
            headers={
                "Origin": "http://172.18.0.1:5173",
                "Access-Control-Request-Method": "GET",
            },
        )

    assert allowed.headers["access-control-allow-origin"] == "http://localhost:5173"
    assert additional.headers["access-control-allow-origin"] == "http://172.18.0.1:5173"
    assert "access-control-allow-origin" not in denied.headers


def test_additional_cors_origins_reject_wildcards_and_paths() -> None:
    """Additional origins follow the same exact-origin validation as the primary one."""
    with pytest.raises(ValidationError):
        Settings(_env_file=None, frontend_additional_origins="https://example.test/path")

    with pytest.raises(ValidationError):
        Settings(_env_file=None, frontend_additional_origins="http://*")


def test_pipecat_ice_servers_are_parsed_and_invalid_values_are_sanitized() -> None:
    settings = Settings(
        _env_file=None,
        pipecat_ice_servers='[{"urls":["stun:stun.example.test:3478"]}]',
    )
    servers = settings.parsed_pipecat_ice_servers
    assert len(servers) == 1
    assert servers[0].urls == ["stun:stun.example.test:3478"]

    invalid = Settings(
        _env_file=None,
        pipecat_ice_servers='{"credential":"private"}',
    )
    with pytest.raises(ValueError) as error:
        _ = invalid.parsed_pipecat_ice_servers
    assert str(error.value) == "PIPECAT_ICE_SERVERS must be a JSON array of ICE server objects"
    assert "private" not in str(error.value)


@pytest.mark.parametrize(
    "settings",
    [
        Settings(_env_file=None, app_env="production", jwt_secret="a" * 48),
        Settings(
            _env_file=None,
            app_env="production",
            database_url="postgresql+psycopg://user:private@localhost/db",
            jwt_secret="replace-with-a-long-random-secret",
        ),
        Settings(
            _env_file=None,
            app_env="production",
            database_url="postgresql+psycopg://user:private@localhost/db",
            jwt_secret="short",
        ),
    ],
)
def test_production_configuration_rejects_missing_or_unsafe_settings(settings: Settings) -> None:
    with pytest.raises(RuntimeError) as error:
        create_app(settings)
    assert "private" not in str(error.value)


def test_production_configuration_accepts_postgresql_and_random_jwt_secret() -> None:
    settings = Settings(
        _env_file=None,
        app_env="production",
        database_url="postgresql+psycopg://user:private@localhost/db",
        jwt_secret="a" * 48,
    )
    application = create_app(settings)
    assert application.title == settings.app_name
