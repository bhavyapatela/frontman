from pathlib import Path

import pytest
from pydantic import SecretStr
from tests.test_db import resolve_test_database_url

from frontman.core.errors import DatabaseError
from frontman.db.session import get_db_identity


def test_missing_test_database_url_fails(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("TEST_DATABASE_URL", raising=False)

    with pytest.raises(RuntimeError, match="TEST_DATABASE_URL is required"):
        resolve_test_database_url()


def test_same_database_rejected_with_safe_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GROQ_API_KEY", "secret-groq")
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:devsecret@localhost:5432/frontman")
    monkeypatch.setenv(
        "TEST_DATABASE_URL", "postgresql+psycopg://u:testsecret@localhost:5432/frontman"
    )

    with pytest.raises(RuntimeError, match="must not target the development database") as exc_info:
        resolve_test_database_url()

    assert "devsecret" not in str(exc_info.value)
    assert "testsecret" not in str(exc_info.value)


def test_dev_database_loaded_from_dotenv_is_protected(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    (tmp_path / ".env").write_text(
        "GROQ_API_KEY=dotenv-key\n"
        "DATABASE_URL=postgresql+psycopg://u:dotenvpass@localhost:5432/frontman\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("TEST_DATABASE_URL", "postgresql+psycopg://u:p@localhost:5432/frontman")

    with pytest.raises(RuntimeError, match="must not target the development database") as exc_info:
        resolve_test_database_url()

    assert "dotenvpass" not in str(exc_info.value)


def test_equivalent_url_representations_rejected(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GROQ_API_KEY", "secret-groq")
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@LOCALHOST/frontman")
    monkeypatch.setenv("TEST_DATABASE_URL", "postgresql://other:x@localhost:5432/frontman")

    with pytest.raises(RuntimeError, match="must not target the development database"):
        resolve_test_database_url()


def test_different_test_database_succeeds(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GROQ_API_KEY", "secret-groq")
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@localhost:5432/frontman")
    monkeypatch.setenv("TEST_DATABASE_URL", "postgresql+psycopg://u:p@localhost:5432/frontman_test")

    result = resolve_test_database_url()
    assert result.get_secret_value().endswith("/frontman_test")


def test_get_db_identity_never_exposes_credentials() -> None:
    url = SecretStr("postgresql+psycopg://dbadmin:UltraSecretPass123@DB.Local:5433/frontman_dev")
    identity = get_db_identity(url)

    assert identity.drivername == "postgresql+psycopg"
    assert identity.host == "db.local"
    assert identity.port == 5433
    assert identity.database == "frontman_dev"
    assert identity.as_tuple() == ("db.local", 5433, "frontman_dev")
    assert "UltraSecretPass123" not in str(identity)
    assert "UltraSecretPass123" not in repr(identity)
    assert "dbadmin" not in str(identity)


def test_get_db_identity_invalid_url_raises_safe_error() -> None:
    bad_url = SecretStr("not-a-valid-url://user:SecretPassword99@:badport/db")
    with pytest.raises(DatabaseError) as exc_info:
        get_db_identity(bad_url)

    assert "SecretPassword99" not in str(exc_info.value)
    assert exc_info.value.code == "INVALID_DATABASE_URL"
