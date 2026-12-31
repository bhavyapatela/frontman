import json
from collections.abc import Iterator
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from pydantic import SecretStr
from typer.testing import CliRunner

import frontman.cli.app as cli_app
from frontman import __version__
from frontman.cli.app import app

runner = CliRunner()
PROJECT_ID = "00000000-0000-0000-0000-000000000001"
GATE_ID = "00000000-0000-0000-0000-000000000002"


@pytest.fixture
def factory_stub(monkeypatch: pytest.MonkeyPatch) -> Mock:
    factory = Mock()
    factory.submit_idea = AsyncMock(return_value={"stage": "planning"})
    factory.run_project = AsyncMock(return_value={"stage": "task_planning"})

    @contextmanager
    def open_factory() -> Iterator[Mock]:
        yield factory

    monkeypatch.setattr(cli_app, "_factory", open_factory)
    return factory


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
        "serve",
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


@pytest.mark.parametrize(
    ("arguments", "method"),
    [
        (["list"], "list_projects"),
        (["inspect", PROJECT_ID], "inspect_project"),
        (["tasks", PROJECT_ID], "list_tasks"),
        (["artifacts", PROJECT_ID, "--verify"], "list_artifacts"),
        (["logs", PROJECT_ID, "--limit", "7"], "list_logs"),
        (["recover", PROJECT_ID], "recover_project"),
    ],
)
def test_read_commands_delegate_to_factory(
    factory_stub: Mock,
    arguments: list[str],
    method: str,
) -> None:
    result = runner.invoke(app, arguments)
    assert result.exit_code == 0, result.output
    getattr(factory_stub, method).assert_called_once()
    assert json.loads(result.output) is not None


def test_init_registers_project_and_emits_json(factory_stub: Mock, tmp_path) -> None:
    result = runner.invoke(app, ["init", "demo", "--repo", str(tmp_path), "--budget", "1234"])
    assert result.exit_code == 0, result.output
    factory_stub.create_project.assert_called_once_with("demo", tmp_path, 1234)
    assert json.loads(result.output) is not None


@pytest.mark.parametrize(
    ("arguments", "method"),
    [
        (["approve", GATE_ID], "approve"),
        (["reject", GATE_ID, "--feedback", "revise this"], "reject"),
    ],
)
def test_gate_commands_resolve_with_the_requested_decision(
    factory_stub: Mock,
    arguments: list[str],
    method: str,
) -> None:
    result = runner.invoke(app, arguments)
    assert result.exit_code == 0, result.output
    kwargs = factory_stub.resolve_approval.call_args.kwargs
    assert kwargs["approved"] is (method == "approve")


@pytest.mark.parametrize(
    ("arguments", "method"),
    [
        (["submit", PROJECT_ID, "A small deterministic mission"], "submit_idea"),
        (["run", PROJECT_ID], "run_project"),
    ],
)
def test_async_workflow_commands_delegate_to_factory(
    factory_stub: Mock,
    arguments: list[str],
    method: str,
) -> None:
    result = runner.invoke(app, arguments)
    assert result.exit_code == 0, result.output
    getattr(factory_stub, method).assert_awaited_once()


def test_status_emits_concise_structured_summary(factory_stub: Mock) -> None:
    factory_stub.inspect_project.return_value = SimpleNamespace(
        project=SimpleNamespace(id=PROJECT_ID, name="demo"),
        current_stage="task_planning",
        run_status="waiting_approval",
        pending_gates=[object()],
        total_tasks=3,
        completed_tasks=1,
        task_counts={"completed": 1, "pending": 2},
        total_tokens=42,
        cost_usd="0.001",
        last_error=None,
    )
    result = runner.invoke(app, ["status", PROJECT_ID])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["stage"] == "task_planning"
    assert payload["pending_gates"] == 1
    assert payload["total_tasks"] == 3
    assert "artifacts" not in payload


def test_config_reports_nonsecret_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        cli_app,
        "_settings",
        lambda: SimpleNamespace(
            database_url=SecretStr("postgresql://user:dbsecret@localhost:5432/frontman"),
            groq_api_key=SecretStr("groqsecret"),
            groq_default_model="model-name",
            max_concurrency=3,
            default_token_budget=9876,
            use_mock_llm=True,
            docker_isolation_enabled=False,
            max_workflow_iterations=8,
        ),
    )
    result = runner.invoke(app, ["config"])
    assert result.exit_code == 0, result.output
    assert "dbsecret" not in result.output
    assert "groqsecret" not in result.output
    assert json.loads(result.output)["use_mock_llm"] is True


def test_init_rejects_missing_repository_before_opening_factory(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    factory_context = Mock(side_effect=AssertionError("factory should not open"))
    monkeypatch.setattr(cli_app, "_factory", factory_context)
    result = runner.invoke(app, ["init", "demo", "--repo", str(tmp_path / "missing")])
    assert result.exit_code != 0
    factory_context.assert_not_called()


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
