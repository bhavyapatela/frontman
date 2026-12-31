from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from frontman.core.errors import ConfigurationError

_ALLOWED_LOG_LEVELS = frozenset({"DEBUG", "INFO", "WARNING", "WARN", "ERROR", "CRITICAL"})


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    groq_api_key: SecretStr
    database_url: SecretStr
    groq_default_model: str = "llama-3.3-70b-versatile"
    llm_max_retries: int = Field(default=3, ge=0)
    llm_timeout_seconds: float = Field(default=30.0, gt=0.0)
    llm_base_backoff_seconds: float = Field(default=0.5, ge=0.0)
    max_concurrency: int = Field(default=4, ge=1)
    default_token_budget: int = Field(default=100_000, ge=1)
    log_level: str = "INFO"
    log_format: Literal["json", "text"] = "json"
    use_mock_llm: bool = False
    docker_isolation_enabled: bool = False
    max_workflow_iterations: int = Field(default=10, ge=1)

    @field_validator("log_level", mode="before")
    @classmethod
    def _validate_log_level(cls, value: object) -> str:
        if not isinstance(value, str):
            raise ValueError("log_level must be a string")
        normalized = value.strip().upper()
        if normalized not in _ALLOWED_LOG_LEVELS:
            raise ValueError(f"Unsupported log_level: {value!r}")
        return normalized

    @field_validator("log_format", mode="before")
    @classmethod
    def _normalize_log_format(cls, value: object) -> str:
        if not isinstance(value, str):
            raise ValueError("log_format must be a string")
        normalized = value.strip().lower()
        if normalized not in {"json", "text"}:
            raise ValueError("log_format must be 'json' or 'text'")
        return normalized


def load_settings() -> Settings:
    try:
        return Settings()  # type: ignore[call-arg]
    except Exception as exc:
        raise ConfigurationError(
            "Failed to load configuration. Ensure GROQ_API_KEY and DATABASE_URL are set.",
            code="CONFIGURATION_LOAD_FAILED",
        ) from exc
