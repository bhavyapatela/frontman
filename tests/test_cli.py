from typer.testing import CliRunner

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
    assert "doctor" in result.output
    assert "init" in result.output
    assert "approve" in result.output
