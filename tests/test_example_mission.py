import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from frontman.agents.contracts import ArtifactType, FileEdit
from frontman.agents.implementer import _ImplementerPayload
from frontman.agents.task_planner import TaskDraft, _TaskPlanPayload
from frontman.core.errors import WorkflowError
from frontman.llm.mock_provider import DeterministicMockProvider
from frontman.orchestrator import (
    ApprovalManager,
    DeliveryOutcome,
    FactoryOrchestrator,
    WorkflowStage,
)
from frontman.orchestrator.approvals import ApprovalError
from frontman.security.audit import SecurityAuditService
from frontman.verification import VerificationRunner
from frontman.workspace.runner import CommandResult
from frontman.workspace.worktree import GitWorktreeManager
from tests.test_factory_e2e import _InMemoryStore

MISSION_FILE = (
    Path(__file__).resolve().parent.parent / "examples" / "todo_api_mission" / "mission.yaml"
)


class _MissionCommandRunner:
    """Deterministic command runner recording verification commands executed on worktrees."""

    def __init__(self) -> None:
        self.commands: list[tuple[list[str], Path]] = []

    def run(self, command: list[str], *, cwd: Path, **_: object) -> CommandResult:
        self.commands.append((list(command), cwd))
        return CommandResult(command=command, returncode=0, stdout="ok", stderr="")


def _parse_mission_yaml(path: Path) -> dict[str, Any]:
    """Parse examples/todo_api_mission/mission.yaml using Python stdlib only."""
    lines = path.read_text(encoding="utf-8").splitlines()
    data: dict[str, Any] = {}
    idx = 0

    while idx < len(lines):
        raw = lines[idx]
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            idx += 1
            continue

        if not raw.startswith(" ") and ":" in stripped:
            key, _, val = stripped.partition(":")
            key = key.strip()
            val = val.strip()

            if val == ">-":
                idx += 1
                block_lines: list[str] = []
                while idx < len(lines):
                    next_line = lines[idx]
                    if next_line.strip() and not next_line.startswith(" "):
                        break
                    if next_line.strip():
                        block_lines.append(next_line.strip())
                    idx += 1
                data[key] = " ".join(block_lines)
                continue

            if not val:
                idx += 1
                items: list[str] = []
                nested: dict[str, Any] = {}
                is_list = False
                is_dict = False
                while idx < len(lines):
                    sub_raw = lines[idx]
                    sub_stripped = sub_raw.strip()
                    if not sub_stripped or sub_stripped.startswith("#"):
                        idx += 1
                        continue
                    if not sub_raw.startswith(" "):
                        break
                    if sub_stripped.startswith("- "):
                        is_list = True
                        items.append(sub_stripped[2:].strip())
                        idx += 1
                        continue
                    if ":" in sub_stripped:
                        is_dict = True
                        sub_key, _, sub_val = sub_stripped.partition(":")
                        sub_key = sub_key.strip()
                        sub_val = sub_val.strip()
                        if not sub_val:
                            idx += 1
                            sub_items: list[str] = []
                            while idx < len(lines):
                                item_raw = lines[idx]
                                item_stripped = item_raw.strip()
                                if not item_stripped or item_stripped.startswith("#"):
                                    idx += 1
                                    continue
                                indent = len(item_raw) - len(item_raw.lstrip(" "))
                                if indent <= 2 and not item_stripped.startswith("- "):
                                    break
                                if item_stripped.startswith("- "):
                                    sub_items.append(item_stripped[2:].strip())
                                    idx += 1
                                else:
                                    break
                            nested[sub_key] = sub_items
                        else:
                            nested[sub_key] = sub_val
                            idx += 1
                        continue
                    idx += 1

                if is_list and not is_dict:
                    data[key] = items
                elif is_dict:
                    data[key] = nested
                else:
                    data[key] = ""
                continue

            data[key] = val
        idx += 1

    return data


def _init_mission_repo(repo: Path) -> None:
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "mission@example.com"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Mission Runner"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    (repo / "src").mkdir()
    (repo / "tests").mkdir()
    (repo / "pyproject.toml").write_text(
        "[project]\nname = 'todo-api'\nversion = '0.1.0'\n[tool.ruff]\n[tool.mypy]\n",
        encoding="utf-8",
    )
    (repo / "README.md").write_text("# Todo API\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", "chore: initial repo"],
        cwd=repo,
        check=True,
        capture_output=True,
    )


def test_mission_yaml_parses_without_third_party_dependencies() -> None:
    mission = _parse_mission_yaml(MISSION_FILE)
    assert mission["name"] == "todo-api"
    assert mission["provider_mode"] == "deterministic_mock"
    assert "todo items" in mission["idea"]
    assert len(mission["acceptance_criteria"]) == 5
    assert mission["verification"]["required_commands"] == ["pytest -v", "ruff check ."]
    assert mission["approvals"]["required"] == ["spec_arch", "task_plan", "final_delivery"]


@pytest.mark.asyncio
async def test_todo_api_mission_end_to_end(tmp_path: Path) -> None:
    mission = _parse_mission_yaml(MISSION_FILE)
    repo = tmp_path / "todo_api_mission_repo"
    repo.mkdir()
    _init_mission_repo(repo)

    store = _InMemoryStore()
    provider = DeterministicMockProvider()
    provider.enqueue_for_schema(
        "_TaskPlanPayload",
        _TaskPlanPayload(
            tasks=[
                TaskDraft(
                    key="todo-store",
                    title="Implement todo persistence store",
                    description="Create TodoItem model and JSON store with title validation.",
                    acceptance_criteria=mission["acceptance_criteria"][2],
                    depends_on=[],
                ),
                TaskDraft(
                    key="todo-http",
                    title="Implement JSON HTTP handlers and tests",
                    description="Add create/list/complete/delete handlers and automated tests.",
                    acceptance_criteria=mission["acceptance_criteria"][0],
                    depends_on=["todo-store"],
                ),
            ]
        ),
    )
    provider.enqueue_for_schema(
        "_ImplementerPayload",
        _ImplementerPayload(
            changed_files=["src/todo_store.py"],
            summary="Implement todo model and local JSON persistence",
            blockers=[],
            file_edits=[
                FileEdit(
                    path="src/todo_store.py",
                    content=(
                        "from dataclasses import dataclass\n\n\n"
                        "@dataclass\n"
                        "class TodoItem:\n"
                        "    id: str\n"
                        "    title: str\n"
                        "    completed: bool = False\n"
                    ),
                    action="create",
                )
            ],
        ),
        _ImplementerPayload(
            changed_files=["src/todo_api.py", "tests/test_todo_api.py"],
            summary="Add todo API endpoints and unit tests",
            blockers=[],
            file_edits=[
                FileEdit(
                    path="src/todo_api.py",
                    content=(
                        "from src.todo_store import TodoItem\n\n\n"
                        "def create_todo(item_id: str, title: str) -> TodoItem:\n"
                        "    cleaned = title.strip()\n"
                        "    if not cleaned:\n"
                        "        raise ValueError('Title must not be blank.')\n"
                        "    return TodoItem(id=item_id, title=cleaned)\n"
                    ),
                    action="create",
                ),
                FileEdit(
                    path="tests/test_todo_api.py",
                    content=(
                        "from src.todo_api import create_todo\n\n\n"
                        "def test_create_todo() -> None:\n"
                        "    item = create_todo('1', 'Write docs')\n"
                        "    assert item.title == 'Write docs'\n"
                    ),
                    action="create",
                ),
            ],
        ),
    )

    cmd_runner = _MissionCommandRunner()
    audit_service = SecurityAuditService()
    approval_manager = ApprovalManager(audit_service=audit_service)
    worktree_manager = GitWorktreeManager()
    verification_runner = VerificationRunner(command_runner=cmd_runner)  # type: ignore[arg-type]

    factory = FactoryOrchestrator.for_testing(
        session_factory=store.session_factory(),
        llm_provider=provider,
        verification_runner=verification_runner,
        worktree_manager=worktree_manager,
        audit_service=audit_service,
        approval_manager=approval_manager,
        use_budget_store=False,
    )

    # 1. init -> register repository
    project = factory.create_project(mission["name"], repo, token_budget=250_000)
    assert project.name == "todo-api"

    # 2. submit -> planner produces requirements & spec, pauses at spec_arch
    p_spec = await factory.submit_idea(project.id, mission["idea"])
    assert p_spec.stage == WorkflowStage.GATE_SPEC_ARCH
    assert p_spec.pending_gate_id is not None

    pending_spec = factory.list_approvals(project.id, pending_only=True)
    assert len(pending_spec) == 1
    assert pending_spec[0].gate_type == mission["approvals"]["required"][0]
    factory.resolve_approval(
        pending_spec[0].id,
        approved=True,
        feedback="Mission specification approved.",
    )

    # 3. run -> architect & task planner produce task graph, pauses at task_plan
    p_plan = await factory.run_project(project.id)
    assert p_plan.stage == WorkflowStage.GATE_TASK_PLAN
    assert p_plan.pending_gate_id is not None

    tasks = factory.list_tasks(project.id)
    assert len(tasks) == 2
    assert any(len(task.depends_on) == 1 for task in tasks)

    pending_plan = factory.list_approvals(project.id, pending_only=True)
    assert len(pending_plan) == 1
    assert pending_plan[0].gate_type == mission["approvals"]["required"][1]
    factory.resolve_approval(
        pending_plan[0].id,
        approved=True,
        feedback="Mission task plan approved.",
    )

    # 4. run -> scheduler + VerificationRunner + SecurityReviewerAgent + IntegrationCoordinator
    p_delivery = await factory.run_project(project.id, max_concurrency=2)
    assert p_delivery.stage == WorkflowStage.GATE_DELIVERY
    assert p_delivery.pending_gate_id is not None

    executed_binaries = {cmd[0] for cmd, _ in cmd_runner.commands}
    assert {"pytest", "ruff"}.issubset(executed_binaries)

    # Inspect task diffs against main before final delivery cleans up merged branches
    all_changed: set[str] = set()
    for task in tasks:
        diff = factory.get_task_diff(project.id, task.id, base_branch="main")
        assert diff.task_id == task.id
        assert diff.base_branch == "main"
        assert diff.patch
        all_changed.update(diff.changed_files)
    assert {"src/todo_store.py", "src/todo_api.py", "tests/test_todo_api.py"}.issubset(all_changed)

    # Delivery before final_delivery approval must fail closed
    with pytest.raises(ApprovalError) as exc_unapproved:
        await factory.deliver_project(project.id)
    assert exc_unapproved.value.code == "GATE_NOT_APPROVED"

    # 5. approve final_delivery -> deliver_project merges to main and records DeliveryReport
    pending_final = factory.list_approvals(project.id, pending_only=True)
    assert len(pending_final) == 1
    assert pending_final[0].gate_type == mission["approvals"]["required"][2]
    factory.resolve_approval(
        pending_final[0].id,
        approved=True,
        feedback="Ready for final delivery.",
    )

    delivery = await factory.deliver_project(project.id)
    assert isinstance(delivery, DeliveryOutcome)
    assert delivery.delivered is True
    assert delivery.delivery_report_id is not None
    assert delivery.artifact_id is not None
    assert delivery.total_tasks == 2
    assert delivery.completed_tasks == 2
    assert delivery.total_tokens > 0
    assert delivery.integration_result is not None
    assert delivery.integration_result.merged is True

    # Merged files exist on main
    assert (repo / "src" / "todo_store.py").is_file()
    assert (repo / "src" / "todo_api.py").is_file()
    assert (repo / "tests" / "test_todo_api.py").is_file()

    # After cleanup_merged_worktrees, task diff fails closed with TASK_WORKTREE_NOT_FOUND
    with pytest.raises(WorkflowError) as exc_cleaned:
        factory.get_task_diff(project.id, tasks[0].id, base_branch="main")
    assert exc_cleaned.value.code == "TASK_WORKTREE_NOT_FOUND"

    # Verify artifacts, checkpoints, verification evidence, and delivery report content
    artifacts = factory.list_artifacts(project.id, verify_checksums=True)
    assert {
        ArtifactType.REQUIREMENTS.value,
        ArtifactType.SPEC.value,
        ArtifactType.ARCHITECTURE.value,
        ArtifactType.TASK_PLAN.value,
        ArtifactType.VERIFICATION_EVIDENCE.value,
        ArtifactType.DELIVERY_REPORT.value,
    }.issubset({a.type for a in artifacts})
    assert all(a.integrity_valid is True for a in artifacts)

    delivery_detail = factory.get_artifact(project.id, delivery.artifact_id, verify_checksum=True)
    assert delivery_detail.integrity_valid is True
    report_json = json.loads(delivery_detail.content)
    assert report_json["project_name"] == "todo-api"
    assert report_json["completed_tasks"] == 2

    checkpoints = factory.list_checkpoints(project.id)
    assert len(checkpoints) >= 4
    assert checkpoints[-1].stage == WorkflowStage.DELIVERED.value

    evidence = factory.list_verification_evidence(project.id)
    assert len(evidence) >= 2
    assert all(item.integrity_valid is True and item.decision == "PASS" for item in evidence)
