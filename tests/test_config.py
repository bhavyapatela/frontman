from pathlib import Path

import pytest
from pydantic import ValidationError as PydanticValidationError

from frontman.core.config import Settings, load_settings
from frontman.core.errors import ConfigurationError, FrontmanError


def test_settings_loads_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@localhost:5432/db")

    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    assert settings.groq_api_key.get_secret_value() == "test-key"
    assert "test-key" not in repr(settings)
    assert "postgresql+psycopg://u:p@localhost:5432/db" not in repr(settings)


def test_load_settings_missing_env_raises_safe_error(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)

    with pytest.raises(RuntimeError, match="GROQ_API_KEY and DATABASE_URL") as exc_info:
        load_settings()

    assert isinstance(exc_info.value, ConfigurationError)
    assert isinstance(exc_info.value, FrontmanError)


def test_settings_extended_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GROQ_API_KEY", "gsk_dummy")
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@localhost:5432/db")

    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    assert settings.max_concurrency == 4
    assert settings.default_token_budget == 100_000
    assert settings.log_level == "INFO"
    assert settings.log_format == "json"
    assert settings.use_mock_llm is False
    assert settings.docker_isolation_enabled is False
    assert settings.max_workflow_iterations == 10


def test_settings_extended_env_overrides_and_normalization(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GROQ_API_KEY", "gsk_dummy")
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@localhost:5432/db")
    monkeypatch.setenv("MAX_CONCURRENCY", "8")
    monkeypatch.setenv("DEFAULT_TOKEN_BUDGET", "250000")
    monkeypatch.setenv("LOG_LEVEL", "debug")
    monkeypatch.setenv("LOG_FORMAT", "TEXT")
    monkeypatch.setenv("USE_MOCK_LLM", "true")
    monkeypatch.setenv("DOCKER_ISOLATION_ENABLED", "true")
    monkeypatch.setenv("MAX_WORKFLOW_ITERATIONS", "15")

    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    assert settings.max_concurrency == 8
    assert settings.default_token_budget == 250_000
    assert settings.log_level == "DEBUG"
    assert settings.log_format == "text"
    assert settings.use_mock_llm is True
    assert settings.docker_isolation_enabled is True
    assert settings.max_workflow_iterations == 15


def test_settings_rejects_invalid_values(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GROQ_API_KEY", "gsk_dummy")
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@localhost:5432/db")

    with pytest.raises(PydanticValidationError):
        Settings(_env_file=None, log_format="xml")  # type: ignore[arg-type, call-arg]

    with pytest.raises(PydanticValidationError):
        Settings(_env_file=None, log_level="TRACE")  # type: ignore[call-arg]

    with pytest.raises(PydanticValidationError):
        Settings(_env_file=None, max_concurrency=0)  # type: ignore[call-arg]

    with pytest.raises(PydanticValidationError):
        Settings(_env_file=None, max_workflow_iterations=0)  # type: ignore[call-arg]
