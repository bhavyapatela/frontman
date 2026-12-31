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
ARTIFACT_ID = "00000000-0000-0000-0000-000000000003"
TASK_ID = "00000000-0000-0000-0000-000000000004"


@pytest.fixture
def factory_stub(monkeypatch: pytest.MonkeyPatch) -> Mock:
    factory = Mock()
    factory.submit_idea = AsyncMock(return_value={"stage": "planning"})
    factory.run_project = AsyncMock(return_value={"stage": "task_planning"})
    factory.deliver_project = AsyncMock(
        return_value={"project_id": PROJECT_ID, "delivered": True, "summary": "Delivered"}
    )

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
        "artifact-show",
        "history",
        "verification",
        "task-diff",
        "deliver",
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


def test_doctor_supports_text_default_and_json_format(monkeypatch: pytest.MonkeyPatch) -> None:
    class AvailableDatabase:
        def __enter__(self) -> "AvailableDatabase":
            return self

        def __exit__(self, exc_type: object, exc_value: object, traceback: object) -> None:
            return None

        def ping(self) -> bool:
            return True

    monkeypatch.setattr(cli_app, "_settings", lambda: SimpleNamespace(database_url="unused"))
    monkeypatch.setattr(
        cli_app,
        "DatabaseSessionManager",
        lambda database_url: AvailableDatabase(),
    )

    text_res = runner.invoke(app, ["doctor"])
    assert text_res.exit_code == 0, text_res.output
    assert "Configuration: OK\nDatabase: OK" in text_res.output

    json_res = runner.invoke(app, ["doctor", "--format", "json"])
    assert json_res.exit_code == 0, json_res.output
    payload = json.loads(json_res.output)
    assert payload["overall_ok"] is True
    assert [c["name"] for c in payload["checks"]] == ["Configuration", "Database"]


@pytest.mark.parametrize(
    "arguments",
    [
        ["init", "   "],
        ["submit", PROJECT_ID, "   "],
        ["reject", GATE_ID, "--feedback", "   "],
    ],
)
def test_empty_string_validation_fails_before_opening_factory(
    monkeypatch: pytest.MonkeyPatch,
    arguments: list[str],
) -> None:
    factory_context = Mock(side_effect=AssertionError("factory should not open"))
    monkeypatch.setattr(cli_app, "_factory", factory_context)
    result = runner.invoke(app, arguments)
    assert result.exit_code != 0
    assert "must not be empty" in result.output
    factory_context.assert_not_called()


def test_new_cli_commands_delegate_to_factory(factory_stub: Mock) -> None:
    import uuid

    pid = uuid.UUID(PROJECT_ID)
    aid = uuid.UUID(ARTIFACT_ID)
    tid = uuid.UUID(TASK_ID)

    factory_stub.get_artifact.return_value = {
        "id": ARTIFACT_ID,
        "project_id": PROJECT_ID,
        "type": "spec",
        "version": 1,
        "checksum": "sha256:1234",
        "is_approved": True,
        "integrity_valid": True,
        "created_at": "2026-01-01T00:00:00Z",
        "content": "# Spec",
    }
    res_art = runner.invoke(app, ["artifact-show", PROJECT_ID, ARTIFACT_ID, "--no-verify"])
    assert res_art.exit_code == 0, res_art.output
    factory_stub.get_artifact.assert_called_once_with(pid, aid, verify_checksum=False)
    assert json.loads(res_art.output)["content"] == "# Spec"

    factory_stub.get_artifact.reset_mock()
    res_art_flag = runner.invoke(app, ["artifacts", PROJECT_ID, "--verify", "--show", ARTIFACT_ID])
    assert res_art_flag.exit_code == 0, res_art_flag.output
    factory_stub.get_artifact.assert_called_once_with(pid, aid, verify_checksum=True)

    factory_stub.list_checkpoints.return_value = [
        {
            "id": ARTIFACT_ID,
            "run_id": GATE_ID,
            "project_id": PROJECT_ID,
            "step_index": 2,
            "stage": "planning",
            "checksum": "sha256:abcd",
            "created_at": "2026-01-01T00:00:00Z",
        }
    ]
    res_hist = runner.invoke(app, ["history", PROJECT_ID, "--limit", "10"])
    assert res_hist.exit_code == 0, res_hist.output
    factory_stub.list_checkpoints.assert_called_once_with(pid, limit=10)
    assert json.loads(res_hist.output)[0]["stage"] == "planning"

    factory_stub.list_verification_evidence.return_value = [
        {
            "artifact_id": ARTIFACT_ID,
            "version": 1,
            "checksum": "sha256:abcd",
            "integrity_valid": True,
            "decision": "PASS",
            "summary": "pytest=passed",
            "checks": [{"name": "pytest", "status": "passed", "returncode": 0}],
            "missing_capabilities": [],
            "created_at": "2026-01-01T00:00:00Z",
        }
    ]
    res_ver = runner.invoke(app, ["verification", PROJECT_ID])
    assert res_ver.exit_code == 0, res_ver.output
    factory_stub.list_verification_evidence.assert_called_once_with(pid)
    assert json.loads(res_ver.output)[0]["decision"] == "PASS"

    factory_stub.get_task_diff.return_value = {
        "task_id": TASK_ID,
        "project_id": PROJECT_ID,
        "branch_name": "frontman/task-1",
        "worktree_path": "/tmp/wt",
        "base_branch": "main",
        "changed_files": ["README.md"],
        "diff_stat": " README.md | 1 +",
        "patch": "+hello",
        "truncated": False,
    }
    res_diff = runner.invoke(app, ["task-diff", PROJECT_ID, TASK_ID, "--base", "main"])
    assert res_diff.exit_code == 0, res_diff.output
    factory_stub.get_task_diff.assert_called_once_with(pid, tid, base_branch="main")
    assert json.loads(res_diff.output)["branch_name"] == "frontman/task-1"

    res_del = runner.invoke(app, ["deliver", PROJECT_ID])
    assert res_del.exit_code == 0, res_del.output
    factory_stub.deliver_project.assert_awaited_once_with(pid)
    assert json.loads(res_del.output)["delivered"] is True


def test_text_format_output_for_status_and_new_commands(factory_stub: Mock) -> None:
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
    status_res = runner.invoke(app, ["status", PROJECT_ID, "--format", "text"])
    assert status_res.exit_code == 0, status_res.output
    assert "Project Status:" in status_res.output
    assert "Stage: task_planning" in status_res.output

    deliver_res = runner.invoke(app, ["deliver", PROJECT_ID, "--format", "text"])
    assert deliver_res.exit_code == 0, deliver_res.output
    assert "Delivery: DELIVERED" in deliver_res.output
