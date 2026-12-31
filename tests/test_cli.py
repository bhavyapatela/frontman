from types import SimpleNamespace

from typer.testing import CliRunner

import frontman.cli.app as cli_app
from frontman import __version__
from frontman.cli.app import app

runner = CliRunner()


def test_cli_help() -> None:
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    assert "FRONTMAN" in result.output


def test_cli_version() -> None:
    result = runner.invoke(app, ["--version"])
    assert result.exit_code == 0
    assert __version__ in result.output


def test_cli_subcommands_registered() -> None:
    result = runner.invoke(app, ["--help"])
    for command in (
        "init",
        "list",
        "inspect",
        "submit",
        "run",
        "approve",
        "reject",
        "tasks",
        "artifacts",
        "status",
        "logs",
        "recover",
        "config",
        "doctor",
    ):
        assert command in result.output


def test_cli_reject_requires_feedback() -> None:
    result = runner.invoke(app, ["reject", "00000000-0000-0000-0000-000000000000"])
    assert result.exit_code != 0
    assert "--feedback" in result.output


def test_cli_rejects_invalid_project_uuid_before_loading_configuration() -> None:
    result = runner.invoke(app, ["tasks", "not-a-uuid"])
    assert result.exit_code != 0
    assert "valid UUID" in result.output


def test_doctor_fails_when_database_ping_returns_false(monkeypatch) -> None:
    class UnavailableDatabase:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc_value, traceback):
            return None

        def ping(self) -> bool:
            return False

    monkeypatch.setattr(cli_app, "_settings", lambda: SimpleNamespace(database_url="unused"))
    monkeypatch.setattr(
        cli_app,
        "DatabaseSessionManager",
        lambda database_url: UnavailableDatabase(),
    )

    result = runner.invoke(app, ["doctor"])
    assert result.exit_code == 1
    assert "Database: unavailable" in result.output
