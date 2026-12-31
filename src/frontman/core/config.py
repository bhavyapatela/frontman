from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    groq_api_key: SecretStr
    database_url: SecretStr
    groq_default_model: str = "llama-3.3-70b-versatile"
    llm_max_retries: int = 3
    llm_timeout_seconds: float = 30.0
    llm_base_backoff_seconds: float = 0.5


def load_settings() -> Settings:
    try:
        return Settings()  # type: ignore[call-arg]
    except Exception as exc:
        raise RuntimeError(
            "Failed to load configuration. Ensure GROQ_API_KEY and DATABASE_URL are set."
        ) from exc
