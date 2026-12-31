import uuid
from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest
from sqlalchemy.orm import Session

from frontman.core.errors import DatabaseError, ValidationError, WorkflowError
from frontman.db.models import ExecutionLog, Task
from frontman.db.repositories import ExecutionLogRepository
from frontman.orchestrator.claiming import (
    claim_next_tasks,
    complete_task,
    fail_task,
    release_claim,
    transition_task_status,
)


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
