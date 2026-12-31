import subprocess
import uuid
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from sqlalchemy.orm import Session, sessionmaker

from frontman.agents.implementer import ImplementerAgent
from frontman.core.errors import DatabaseError, ValidationError, WorkflowError
from frontman.db.models import ApprovalGate, ExecutionLog, Task
from frontman.db.repositories import ExecutionLogRepository, TaskRepository
from frontman.llm.mock_provider import DeterministicMockProvider
from frontman.orchestrator.claiming import (
    claim_next_tasks,
    complete_task,
    fail_task,
    propagate_blocked_dependents,
    release_claim,
    transition_task_status,
)
from frontman.orchestrator.scheduler import TaskScheduler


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

    def _scalars(self, stmt: object) -> list[Task]:
        stmt_text = str(stmt)
        if "FOR UPDATE SKIP LOCKED" in stmt_text:
            ready: list[Task] = []
            for task in self.tasks.values():
                if task.status != "pending":
                    continue
                if all(dep.status == "completed" for dep in task.dependencies):
                    ready.append(task)
            return ready[:1] if "LIMIT" in stmt_text and "limit=1" in stmt_text else ready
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
    assert "FOR UPDATE SKIP LOCKED" in str(executed_stmt)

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
