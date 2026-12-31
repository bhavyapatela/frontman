import subprocess
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session, sessionmaker

from frontman.agents.contracts import FileEdit
from frontman.agents.implementer import ImplementerAgent, _ImplementerPayload
from frontman.agents.security_reviewer import SecurityReviewerAgent
from frontman.agents.verifier import VerifierAgent
from frontman.core.errors import DatabaseError, ValidationError, WorkflowError
from frontman.db.models import ApprovalGate, ExecutionLog, Task
from frontman.db.repositories import ExecutionLogRepository, TaskRepository
from frontman.llm.mock_provider import DeterministicMockProvider
from frontman.orchestrator.approvals import ApprovalManager, GateType
from frontman.orchestrator.claiming import (
    claim_next_tasks,
    complete_task,
    fail_task,
    propagate_blocked_dependents,
    release_claim,
    transition_task_status,
)
from frontman.orchestrator.integrator import IntegrationCoordinator
from frontman.orchestrator.scheduler import TaskScheduler
from frontman.security.audit import SecurityAuditService
from frontman.verification import VerificationRunner
from frontman.workspace import GitWorktreeManager, WorkspaceManager
from frontman.workspace.runner import ApprovalRequiredError, CommandResult


class _ClaimingSessionHarness:
    def __init__(self) -> None:
        self.tasks: dict[uuid.UUID, Task] = {}
        self.logs: list[ExecutionLog] = []
        self.session = MagicMock(spec=Session)
        self.session.get.side_effect = self._get
        self.session.add.side_effect = self._add
        self.session.scalars.side_effect = self._scalars
        self.session.execute.side_effect = self._execute

    def _get(self, model: object, obj_id: uuid.UUID) -> object | None:
        if model is Task:
            return self.tasks.get(obj_id)
        return None

    def _add(self, obj: object) -> None:
        if isinstance(obj, ExecutionLog):
            if obj.id is None:
                obj.id = uuid.uuid4()
            self.logs.append(obj)

    def _scalars(self, stmt: object) -> list[Any]:
        column_descriptions = getattr(stmt, "column_descriptions", None) or []
        entities = [desc.get("entity") for desc in column_descriptions if isinstance(desc, dict)]
        if ApprovalGate in entities:
            gates = list(getattr(self, "gates", {}).values())
            compiled = stmt.compile() if hasattr(stmt, "compile") else None
            params = dict(compiled.params) if compiled is not None else {}
            uuids = [v for v in params.values() if isinstance(v, uuid.UUID)]
            if uuids:
                pid = uuids[0]
                gates = [g for g in gates if g.project_id == pid]
            status_vals = [v for k, v in params.items() if "status" in k and isinstance(v, str)]
            if status_vals:
                gates = [g for g in gates if g.status == status_vals[0]]
            return gates

        lock_options = getattr(stmt, "_for_update_arg", None)
        if lock_options is not None and lock_options.skip_locked:
            ready: list[Task] = []
            for task in self.tasks.values():
                if task.status != "pending":
                    continue
                if all(dep.status == "completed" for dep in task.dependencies):
                    ready.append(task)
            limit_clause = getattr(stmt, "_limit_clause", None)
            limit = getattr(limit_clause, "value", None)
            return ready[:limit] if isinstance(limit, int) else ready
        return list(self.tasks.values())

    def _execute(self, _stmt: object) -> object:
        res = MagicMock()
        res.all.return_value = []
        return res

    def add_task(
        self,
        *,
        project_id: uuid.UUID,
        title: str,
        status: str = "pending",
        depends_on: list[Task] | None = None,
    ) -> Task:
        task = Task(
            id=uuid.uuid4(),
            project_id=project_id,
            title=title,
            description=f"Desc for {title}",
            acceptance_criteria="Tests pass",
            status=status,
            retry_count=0,
            created_at=datetime.now(UTC),
        )
        task.dependencies = list(depends_on or [])
        self.tasks[task.id] = task
        return task


def test_claim_next_tasks_uses_skip_locked_and_respects_dependencies() -> None:
    harness = _ClaimingSessionHarness()
    project_id = uuid.uuid4()
    t1 = harness.add_task(project_id=project_id, title="T1", status="pending")
    t2 = harness.add_task(project_id=project_id, title="T2", status="pending", depends_on=[t1])

    claimed = claim_next_tasks(harness.session, project_id=project_id, worker_id="w1", limit=2)
    assert [t.id for t in claimed] == [t1.id]
    assert t1.status == "claimed"
    assert t1.claimed_by == "w1"
    assert t2.status == "pending"

    # Verify compiled SQL includes FOR UPDATE SKIP LOCKED
    executed_stmt = harness.session.scalars.call_args[0][0]
    compiled_stmt = executed_stmt.compile(dialect=postgresql.dialect())
    assert "FOR UPDATE SKIP LOCKED" in str(compiled_stmt)

    # Complete t1 -> t2 becomes claimable
    transition_task_status(harness.session, t1.id, expected_from="claimed", to_status="in_progress")
    transition_task_status(
        harness.session, t1.id, expected_from="in_progress", to_status="verifying"
    )
    transition_task_status(harness.session, t1.id, expected_from="verifying", to_status="verified")
    transition_task_status(
        harness.session, t1.id, expected_from="verified", to_status="integrating"
    )
    complete_task(harness.session, t1.id)
    assert t1.status == "completed"

    claimed_next = claim_next_tasks(harness.session, project_id=project_id, worker_id="w2", limit=1)
    assert [t.id for t in claimed_next] == [t2.id]


def test_transition_release_and_retry_aware_fail_task() -> None:
    harness = _ClaimingSessionHarness()
    project_id = uuid.uuid4()
    task = harness.add_task(project_id=project_id, title="Retryable", status="claimed")
    task.claimed_by = "w1"
    task.claimed_at = datetime.now(UTC)

    with pytest.raises(ValidationError):
        transition_task_status(harness.session, task.id, to_status="unknown_state")

    with pytest.raises(DatabaseError):
        transition_task_status(harness.session, uuid.uuid4(), to_status="pending")

    with pytest.raises(WorkflowError) as exc_illegal:
        transition_task_status(harness.session, task.id, to_status="completed")
    assert exc_illegal.value.code == "INVALID_TASK_TRANSITION"

    release_claim(harness.session, task.id)
    assert task.status == "pending"
    assert task.claimed_by is None

    # Re-claim and fail with max_retries=2 -> re-queues twice, fails on 3rd
    log_repo = ExecutionLogRepository()
    transition_task_status(harness.session, task.id, to_status="claimed")
    fail_task(harness.session, task.id, "err 1", max_retries=2, log_repo=log_repo)
    assert task.status == "pending"
    assert task.retry_count == 1

    transition_task_status(harness.session, task.id, to_status="claimed")
    fail_task(harness.session, task.id, "err 2", max_retries=2, log_repo=log_repo)
    assert task.status == "pending"
    assert task.retry_count == 2

    transition_task_status(harness.session, task.id, to_status="claimed")
    fail_task(harness.session, task.id, "err 3", max_retries=2, log_repo=log_repo)
    assert task.status == "failed"
    assert task.retry_count == 2
    assert len(harness.logs) == 3
    assert [log.action for log in harness.logs] == [
        "task_requeued",
        "task_requeued",
        "task_failed",
    ]


class _SchedulerHarness(_ClaimingSessionHarness):
    def __init__(self) -> None:
        super().__init__()
        self.gates: dict[uuid.UUID, ApprovalGate] = {}
        self.task_repo = MagicMock(spec=TaskRepository)
        self.task_repo.list_for_project.side_effect = lambda _s, pid, status=None: [
            t
            for t in self.tasks.values()
            if t.project_id == pid and (status is None or t.status == status)
        ]
        self.task_repo.get.side_effect = lambda _s, tid: self.tasks.get(tid)
        self.log_repo = MagicMock(spec=ExecutionLogRepository)
        self.log_repo.append.side_effect = self._append_log

    def _get(self, model: object, obj_id: uuid.UUID) -> object | None:
        if model is ApprovalGate:
            return self.gates.get(obj_id)
        return super()._get(model, obj_id)

    def _add(self, obj: object) -> None:
        if isinstance(obj, ApprovalGate):
            if obj.id is None:
                obj.id = uuid.uuid4()
            self.gates[obj.id] = obj
            return
        super()._add(obj)

    def _append_log(
        self,
        _session: Session,
        project_id: uuid.UUID,
        agent_role: str,
        action: str,
        status: str,
        details: dict[str, object] | None = None,
        task_id: uuid.UUID | None = None,
    ) -> ExecutionLog:
        entry = ExecutionLog(
            id=uuid.uuid4(),
            project_id=project_id,
            task_id=task_id,
            agent_role=agent_role,
            action=action,
            status=status,
            details=dict(details or {}),
        )
        self.logs.append(entry)
        return entry

    def session_factory(self) -> sessionmaker[Session]:
        harness = self

        class _Factory:
            def __call__(self) -> Session:
                return harness.session

        return _Factory()  # type: ignore[return-value]


def _init_git_repo(repo: Path) -> None:
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "test@example.com"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Test User"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    (repo / "README.md").write_text("# Demo\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)


def test_propagate_blocked_dependents_transitive() -> None:
    harness = _ClaimingSessionHarness()
    project_id = uuid.uuid4()
    t_failed = harness.add_task(project_id=project_id, title="Failed root", status="failed")
    t_child = harness.add_task(
        project_id=project_id, title="Child", status="pending", depends_on=[t_failed]
    )
    t_grandchild = harness.add_task(
        project_id=project_id, title="Grandchild", status="pending", depends_on=[t_child]
    )
    t_unrelated = harness.add_task(project_id=project_id, title="Unrelated", status="pending")

    blocked_ids = propagate_blocked_dependents(harness.session, project_id)
    assert blocked_ids == [t_child.id, t_grandchild.id]
    assert t_child.status == "blocked"
    assert t_grandchild.status == "blocked"
    assert t_unrelated.status == "pending"
    assert len(harness.logs) == 2
    assert all(log.action == "task_blocked_by_dependency" for log in harness.logs)


@pytest.mark.asyncio
async def test_scheduler_detects_dependency_deadlock_and_fails_closed(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_git_repo(repo)

    harness = _SchedulerHarness()
    project_id = uuid.uuid4()
    t_a = harness.add_task(project_id=project_id, title="A", status="pending")
    t_b = harness.add_task(project_id=project_id, title="B", status="pending", depends_on=[t_a])
    t_a.dependencies = [t_b]

    scheduler = TaskScheduler(
        session_factory=harness.session_factory(),
        implementer=ImplementerAgent(DeterministicMockProvider()),
        task_repo=harness.task_repo,
        log_repo=harness.log_repo,
    )

    with pytest.raises(WorkflowError) as exc_deadlock:
        await scheduler.run_project_tasks(project_id=project_id, repo_root=repo)

    assert exc_deadlock.value.code == "DEPENDENCY_DEADLOCK"
    assert t_a.status == "blocked"
    assert t_b.status == "blocked"
    assert any(log.action == "dependency_deadlock_detected" for log in harness.logs)


class _PassCommandRunner:
    def run(self, command: list[str], *, cwd: Path, **_: object) -> CommandResult:
        _ = cwd
        return CommandResult(command=command, returncode=0, stdout="ok", stderr="")


class _ApprovalCommandRunner:
    def run(self, command: list[str], *, cwd: Path, **_: object) -> CommandResult:
        _ = (command, cwd)
        raise ApprovalRequiredError("alembic upgrade requires approval")


class _FailPytestRunner:
    def run(self, command: list[str], *, cwd: Path, **_: object) -> CommandResult:
        _ = cwd
        code = 1 if command[0] == "pytest" else 0
        return CommandResult(command=command, returncode=code, stdout="", stderr="failed")


@pytest.mark.asyncio
async def test_scheduler_parallel_execution_and_serialized_integration(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_git_repo(repo)
    (repo / "tests").mkdir()
    (repo / "src").mkdir()
    (repo / "pyproject.toml").write_text("[tool.ruff]\n[tool.mypy]\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "setup"], cwd=repo, check=True, capture_output=True)

    harness = _SchedulerHarness()
    project_id = uuid.uuid4()
    t1 = harness.add_task(project_id=project_id, title="Module A", status="pending")
    t2 = harness.add_task(project_id=project_id, title="Module B", status="pending")
    t3 = harness.add_task(
        project_id=project_id,
        title="Wire A and B",
        status="pending",
        depends_on=[t1, t2],
    )

    provider = DeterministicMockProvider(
        responses=[
            _ImplementerPayload(
                changed_files=["src/mod_a.py"],
                summary="Create mod_a",
                blockers=[],
                file_edits=[FileEdit(path="src/mod_a.py", content="A = 1\n", action="create")],
            ),
            _ImplementerPayload(
                changed_files=["src/mod_b.py"],
                summary="Create mod_b",
                blockers=[],
                file_edits=[FileEdit(path="src/mod_b.py", content="B = 2\n", action="create")],
            ),
            _ImplementerPayload(
                changed_files=["src/main.py"],
                summary="Create main",
                blockers=[],
                file_edits=[FileEdit(path="src/main.py", content="C = 3\n", action="create")],
            ),
        ]
    )

    wt_mgr = GitWorktreeManager()
    verification_runner = VerificationRunner(command_runner=_PassCommandRunner())  # type: ignore[arg-type]
    audit = SecurityAuditService()
    scheduler = TaskScheduler(
        session_factory=harness.session_factory(),
        implementer=ImplementerAgent(
            provider,
            workspace_manager=WorkspaceManager(),
            worktree_manager=wt_mgr,
        ),
        verifier=VerifierAgent(verification_runner),
        security_reviewer=SecurityReviewerAgent(audit_service=audit),
        worktree_manager=wt_mgr,
        integrator=IntegrationCoordinator(worktree_mgr=wt_mgr, verifier=verification_runner),
        audit_service=audit,
        task_repo=harness.task_repo,
        log_repo=harness.log_repo,
        max_concurrency=2,
    )

    outcome = await scheduler.run_project_tasks(project_id=project_id, repo_root=repo)
    assert outcome.all_completed is True, [(entry.action, entry.details) for entry in harness.logs]
    assert set(outcome.completed_task_ids) == {t1.id, t2.id, t3.id}
    assert t1.branch_name == f"frontman/task-{t1.id}"
    integ_wt = (repo / ".worktrees" / "_integration").resolve()
    assert (integ_wt / "src" / "mod_a.py").is_file()
    assert (integ_wt / "src" / "mod_b.py").is_file()
    assert (integ_wt / "src" / "main.py").is_file()


@pytest.mark.asyncio
async def test_scheduler_escalates_security_findings_and_approval_required(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_git_repo(repo)
    (repo / "tests").mkdir()
    (repo / "pyproject.toml").write_text("[tool.ruff]\n[tool.mypy]\n", encoding="utf-8")
    subprocess.run(["git", "add", "pyproject.toml"], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", "add verification config"],
        cwd=repo,
        check=True,
        capture_output=True,
    )

    harness = _SchedulerHarness()
    project_id = uuid.uuid4()
    t_sec = harness.add_task(project_id=project_id, title="Risky change", status="pending")

    provider = DeterministicMockProvider(
        responses=[
            _ImplementerPayload(
                changed_files=["bad.py"],
                summary="Add subprocess call",
                blockers=[],
                file_edits=[
                    FileEdit(
                        path="bad.py",
                        content="import subprocess\nsubprocess.run('ls', shell=True)\n",
                        action="create",
                    )
                ],
            )
        ]
    )
    wt_mgr = GitWorktreeManager()
    audit = SecurityAuditService()
    approvals = ApprovalManager(audit_service=audit, log_repo=harness.log_repo)
    verification_runner = VerificationRunner(command_runner=_PassCommandRunner())  # type: ignore[arg-type]
    scheduler = TaskScheduler(
        session_factory=harness.session_factory(),
        implementer=ImplementerAgent(
            provider,
            workspace_manager=WorkspaceManager(),
            worktree_manager=wt_mgr,
        ),
        verifier=VerifierAgent(verification_runner),
        security_reviewer=SecurityReviewerAgent(audit_service=audit),
        worktree_manager=wt_mgr,
        approval_manager=approvals,
        audit_service=audit,
        task_repo=harness.task_repo,
        log_repo=harness.log_repo,
    )

    outcome = await scheduler.run_project_tasks(project_id=project_id, repo_root=repo)
    assert outcome.high_risk_gate_id is not None
    assert t_sec.status == "blocked"
    assert harness.gates[outcome.high_risk_gate_id].gate_type == GateType.HIGH_RISK.value

    # ApprovalRequiredError during verification also escalates to GATE_HIGH_RISK
    harness2 = _SchedulerHarness()
    project_id2 = uuid.uuid4()
    t_app = harness2.add_task(project_id=project_id2, title="Migration check", status="pending")
    approvals2 = ApprovalManager(log_repo=harness2.log_repo)
    scheduler2 = TaskScheduler(
        session_factory=harness2.session_factory(),
        implementer=ImplementerAgent(DeterministicMockProvider()),
        verifier=VerifierAgent(
            VerificationRunner(command_runner=_ApprovalCommandRunner())  # type: ignore[arg-type]
        ),
        approval_manager=approvals2,
        task_repo=harness2.task_repo,
        log_repo=harness2.log_repo,
    )
    outcome2 = await scheduler2.run_project_tasks(project_id=project_id2, repo_root=repo)
    assert outcome2.high_risk_gate_id is not None
    assert t_app.status == "blocked"


@pytest.mark.asyncio
async def test_scheduler_retries_and_propagates_upstream_failure(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_git_repo(repo)
    (repo / "tests").mkdir()

    harness = _SchedulerHarness()
    project_id = uuid.uuid4()
    t_fail = harness.add_task(project_id=project_id, title="Failing task", status="pending")
    t_downstream = harness.add_task(
        project_id=project_id,
        title="Downstream",
        status="pending",
        depends_on=[t_fail],
    )

    scheduler = TaskScheduler(
        session_factory=harness.session_factory(),
        implementer=ImplementerAgent(DeterministicMockProvider()),
        verifier=VerifierAgent(
            VerificationRunner(command_runner=_FailPytestRunner())  # type: ignore[arg-type]
        ),
        task_repo=harness.task_repo,
        log_repo=harness.log_repo,
        max_retries=1,
    )

    outcome = await scheduler.run_project_tasks(project_id=project_id, repo_root=repo)
    assert outcome.all_completed is False
    assert t_fail.status == "failed"
    assert t_fail.retry_count == 1
    assert t_downstream.status == "blocked"
    assert t_fail.id in outcome.failed_task_ids
    assert t_downstream.id in outcome.blocked_task_ids


@pytest.mark.asyncio
async def test_scheduler_high_risk_pause_and_resume_after_approval(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_git_repo(repo)
    (repo / "tests").mkdir()
    (repo / "src").mkdir()
    (repo / "pyproject.toml").write_text("[tool.ruff]\n[tool.mypy]\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "setup"], cwd=repo, check=True, capture_output=True)

    harness = _SchedulerHarness()
    project_id = uuid.uuid4()
    t_risk = harness.add_task(project_id=project_id, title="Risky task", status="pending")
    t_next = harness.add_task(
        project_id=project_id,
        title="Follow-up task",
        status="pending",
        depends_on=[t_risk],
    )

    provider = DeterministicMockProvider(
        responses=[
            _ImplementerPayload(
                changed_files=["src/risky.py"],
                summary="Initial risky draft",
                blockers=[],
                file_edits=[
                    FileEdit(
                        path="src/risky.py",
                        content="import subprocess\nsubprocess.run('ls', shell=True)\n",
                        action="create",
                    )
                ],
            ),
            _ImplementerPayload(
                changed_files=["src/risky.py"],
                summary="Safe rewrite",
                blockers=[],
                file_edits=[
                    FileEdit(
                        path="src/risky.py",
                        content="def safe_run() -> str:\n    return 'ok'\n",
                        action="create",
                    )
                ],
            ),
            _ImplementerPayload(
                changed_files=["src/followup.py"],
                summary="Follow-up",
                blockers=[],
                file_edits=[
                    FileEdit(
                        path="src/followup.py",
                        content="FOLLOWUP = True\n",
                        action="create",
                    )
                ],
            ),
        ]
    )

    wt_mgr = GitWorktreeManager()
    audit = SecurityAuditService()
    approvals = ApprovalManager(audit_service=audit, log_repo=harness.log_repo)
    verification_runner = VerificationRunner(command_runner=_PassCommandRunner())  # type: ignore[arg-type]
    scheduler = TaskScheduler(
        session_factory=harness.session_factory(),
        implementer=ImplementerAgent(
            provider,
            workspace_manager=WorkspaceManager(),
            worktree_manager=wt_mgr,
        ),
        verifier=VerifierAgent(verification_runner),
        security_reviewer=SecurityReviewerAgent(audit_service=audit),
        worktree_manager=wt_mgr,
        integrator=IntegrationCoordinator(worktree_mgr=wt_mgr, verifier=verification_runner),
        approval_manager=approvals,
        audit_service=audit,
        task_repo=harness.task_repo,
        log_repo=harness.log_repo,
    )

    first = await scheduler.run_project_tasks(project_id=project_id, repo_root=repo)
    assert first.high_risk_gate_id is not None
    assert first.all_completed is False
    assert t_risk.status == "blocked"
    assert t_next.status == "pending"

    approvals.resolve_gate(
        harness.session,
        gate_id=first.high_risk_gate_id,
        approved=True,
        feedback="Approved with safe rewrite",
    )

    resumed = await scheduler.run_project_tasks(
        project_id=project_id,
        repo_root=repo,
        high_risk_approved=True,
    )
    assert resumed.all_completed is True
    assert resumed.high_risk_gate_id is None
    assert set(resumed.completed_task_ids) == {t_risk.id, t_next.id}
    assert any(log.action == "high_risk_task_resumed" for log in harness.logs)


@pytest.mark.asyncio
async def test_scheduler_parallel_execution_reuses_existing_worktrees(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_git_repo(repo)
    (repo / "tests").mkdir()
    (repo / "src").mkdir()
    (repo / "pyproject.toml").write_text("[tool.ruff]\n[tool.mypy]\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "setup"], cwd=repo, check=True, capture_output=True)

    wt_mgr = GitWorktreeManager()
    wt_mgr.ensure_integration_branch(repo)

    harness = _SchedulerHarness()
    project_id = uuid.uuid4()
    t1 = harness.add_task(project_id=project_id, title="Pre-existing WT", status="pending")
    t2 = harness.add_task(project_id=project_id, title="Fresh WT", status="pending")
    t3 = harness.add_task(project_id=project_id, title="Second Fresh WT", status="pending")

    # Pre-create t1's worktree to verify idempotent reuse under concurrent execution
    wt_mgr.create_worktree(repo, str(t1.id), base_branch="frontman/integration")

    provider = DeterministicMockProvider(
        responses=[
            _ImplementerPayload(
                changed_files=["src/pre.py"],
                summary="Pre",
                blockers=[],
                file_edits=[FileEdit(path="src/pre.py", content="PRE = 1\n", action="create")],
            ),
            _ImplementerPayload(
                changed_files=["src/fresh1.py"],
                summary="Fresh1",
                blockers=[],
                file_edits=[FileEdit(path="src/fresh1.py", content="F1 = 1\n", action="create")],
            ),
            _ImplementerPayload(
                changed_files=["src/fresh2.py"],
                summary="Fresh2",
                blockers=[],
                file_edits=[FileEdit(path="src/fresh2.py", content="F2 = 2\n", action="create")],
            ),
        ]
    )

    verification_runner = VerificationRunner(command_runner=_PassCommandRunner())  # type: ignore[arg-type]
    scheduler = TaskScheduler(
        session_factory=harness.session_factory(),
        implementer=ImplementerAgent(
            provider,
            workspace_manager=WorkspaceManager(),
            worktree_manager=wt_mgr,
        ),
        verifier=VerifierAgent(verification_runner),
        security_reviewer=SecurityReviewerAgent(),
        worktree_manager=wt_mgr,
        integrator=IntegrationCoordinator(worktree_mgr=wt_mgr, verifier=verification_runner),
        task_repo=harness.task_repo,
        log_repo=harness.log_repo,
        max_concurrency=3,
    )

    outcome = await scheduler.run_project_tasks(project_id=project_id, repo_root=repo)
    assert outcome.all_completed is True
    assert set(outcome.completed_task_ids) == {t1.id, t2.id, t3.id}
