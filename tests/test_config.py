from pathlib import Path

import pytest

from frontman.core.config import Settings, load_settings


def test_settings_loads_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@localhost:5432/db")

    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    assert settings.groq_api_key.get_secret_value() == "test-key"
    assert "test-key" not in repr(settings)


def test_load_settings_missing_env_raises_safe_error(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)

    with pytest.raises(RuntimeError, match="GROQ_API_KEY and DATABASE_URL"):
        load_settings()
