import uuid
from collections.abc import Collection
from datetime import UTC, datetime

from sqlalchemy import and_, exists, select
from sqlalchemy.orm import Session

from frontman.core.errors import DatabaseError, ValidationError, WorkflowError
from frontman.db.models import Task, task_dependencies
from frontman.db.repositories import ExecutionLogRepository

VALID_TASK_STATUSES: frozenset[str] = frozenset(
    {
        "pending",
        "claimed",
        "in_progress",
        "verifying",
        "verified",
        "integrating",
        "completed",
        "failed",
        "blocked",
    }
)

TASK_TRANSITIONS: dict[str, frozenset[str]] = {
    "pending": frozenset({"claimed", "blocked", "failed"}),
    "claimed": frozenset({"in_progress", "pending", "blocked", "failed"}),
    "in_progress": frozenset({"verifying", "pending", "blocked", "failed"}),
    "verifying": frozenset({"verified", "pending", "blocked", "failed"}),
    "verified": frozenset({"integrating", "completed", "pending", "blocked", "failed"}),
    "integrating": frozenset({"completed", "verified", "pending", "blocked", "failed"}),
    "blocked": frozenset({"pending", "failed"}),
    "failed": frozenset({"pending"}),
    "completed": frozenset(),
}


def claim_next_tasks(
    session: Session,
    *,
    project_id: uuid.UUID,
    worker_id: str,
    limit: int = 1,
) -> list[Task]:
    dep_alias = Task.__table__.alias("dep_task")
    incomplete_dep_exists = exists(
        select(1)
        .select_from(
            task_dependencies.join(
                dep_alias,
                task_dependencies.c.depends_on_task_id == dep_alias.c.id,
            )
        )
        .where(
            and_(
                task_dependencies.c.task_id == Task.id,
                dep_alias.c.status != "completed",
            )
        )
    )

    stmt = (
        select(Task)
        .where(
            Task.project_id == project_id,
            Task.status == "pending",
            ~incomplete_dep_exists,
        )
        .order_by(Task.created_at.asc())
        .limit(limit)
        .with_for_update(skip_locked=True)
    )

    claimed = list(session.scalars(stmt))
    now = datetime.now(UTC)
    for task in claimed:
        task.status = "claimed"
        task.claimed_by = worker_id
        task.claimed_at = now
    session.flush()
    return claimed


def transition_task_status(
    session: Session,
    task_id: uuid.UUID,
    *,
    expected_from: str | Collection[str] | None = None,
    to_status: str,
    branch_name: str | None = None,
    worktree_path: str | None = None,
    clear_claim: bool = False,
) -> Task:
    if to_status not in VALID_TASK_STATUSES:
        raise ValidationError(
            f"Unsupported task status: {to_status!r}.",
            code="INVALID_TASK_STATUS",
            context={"task_id": str(task_id), "to_status": to_status},
        )

    task = session.get(Task, task_id)
    if task is None:
        raise DatabaseError(
            f"Task {task_id} not found.",
            code="TASK_NOT_FOUND",
            recoverable=False,
            context={"task_id": str(task_id)},
        )

    if expected_from is not None:
        allowed_from = {expected_from} if isinstance(expected_from, str) else set(expected_from)
        if task.status not in allowed_from:
            raise WorkflowError(
                f"Task {task_id} expected status in {sorted(allowed_from)}, got {task.status!r}.",
                code="INVALID_TASK_TRANSITION",
                context={
                    "task_id": str(task_id),
                    "current_status": task.status,
                    "expected_from": sorted(allowed_from),
                    "to_status": to_status,
                },
            )

    if task.status != to_status:
        allowed_targets = TASK_TRANSITIONS.get(task.status, frozenset())
        if to_status not in allowed_targets:
            raise WorkflowError(
                f"Illegal task status transition from {task.status!r} to {to_status!r}.",
                code="INVALID_TASK_TRANSITION",
                context={
                    "task_id": str(task_id),
                    "from_status": task.status,
                    "to_status": to_status,
                },
            )
        task.status = to_status

    if branch_name is not None:
        task.branch_name = branch_name
    if worktree_path is not None:
        task.worktree_path = worktree_path
    if clear_claim:
        task.claimed_by = None
        task.claimed_at = None

    session.flush()
    return task


def release_claim(
    session: Session,
    task_id: uuid.UUID,
    *,
    to_status: str = "pending",
) -> Task:
    return transition_task_status(
        session,
        task_id,
        expected_from=("claimed", "in_progress", "verifying"),
        to_status=to_status,
        clear_claim=True,
    )


def complete_task(session: Session, task_id: uuid.UUID) -> Task:
    return transition_task_status(
        session,
        task_id,
        expected_from=("integrating", "verified"),
        to_status="completed",
    )


def fail_task(
    session: Session,
    task_id: uuid.UUID,
    reason: str,
    *,
    max_retries: int = 2,
    log_repo: ExecutionLogRepository | None = None,
) -> Task:
    if max_retries < 0:
        raise ValidationError(
            "max_retries must be >= 0.",
            code="INVALID_MAX_RETRIES",
            context={"max_retries": max_retries},
        )

    task = session.get(Task, task_id)
    if task is None:
        raise DatabaseError(
            f"Task {task_id} not found.",
            code="TASK_NOT_FOUND",
            recoverable=False,
            context={"task_id": str(task_id)},
        )

    if task.retry_count < max_retries:
        task.retry_count += 1
        target_status = "pending"
        action = "task_requeued"
    else:
        target_status = "failed"
        action = "task_failed"

    transition_task_status(
        session,
        task_id,
        to_status=target_status,
        clear_claim=True,
    )
    repo = log_repo or ExecutionLogRepository()
    repo.append(
        session,
        project_id=task.project_id,
        task_id=task.id,
        agent_role="scheduler",
        action=action,
        status=target_status,
        details={
            "reason": reason,
            "retry_count": task.retry_count,
            "max_retries": max_retries,
        },
    )
    session.flush()
    return task


def propagate_blocked_dependents(
    session: Session,
    project_id: uuid.UUID,
    *,
    log_repo: ExecutionLogRepository | None = None,
) -> list[uuid.UUID]:
    tasks = list(
        session.scalars(
            select(Task).where(Task.project_id == project_id).order_by(Task.created_at.asc())
        )
    )
    if not tasks:
        return []

    by_id: dict[uuid.UUID, Task] = {task.id: task for task in tasks}
    dep_ids_by_task: dict[uuid.UUID, list[uuid.UUID]] = {
        task.id: [dep.id for dep in task.dependencies] for task in tasks
    }

    dep_rows = session.execute(
        select(
            task_dependencies.c.task_id,
            task_dependencies.c.depends_on_task_id,
        ).where(task_dependencies.c.task_id.in_(list(by_id.keys())))
    ).all()
    for row in dep_rows:
        t_id, dep_id = row[0], row[1]
        if t_id in dep_ids_by_task and dep_id not in dep_ids_by_task[t_id]:
            dep_ids_by_task[t_id].append(dep_id)

    repo = log_repo or ExecutionLogRepository()
    blocked_ids: list[uuid.UUID] = []

    while True:
        progressed = False
        for task in tasks:
            if task.status != "pending":
                continue
            blocking_deps = [
                dep_id
                for dep_id in dep_ids_by_task.get(task.id, [])
                if dep_id in by_id and by_id[dep_id].status in {"failed", "blocked"}
            ]
            if blocking_deps:
                task.status = "blocked"
                task.claimed_by = None
                task.claimed_at = None
                blocked_ids.append(task.id)
                repo.append(
                    session,
                    project_id=project_id,
                    task_id=task.id,
                    agent_role="scheduler",
                    action="task_blocked_by_dependency",
                    status="blocked",
                    details={
                        "blocking_dependency_ids": [str(dep_id) for dep_id in blocking_deps],
                    },
                )
                progressed = True
        if not progressed:
            break

    if blocked_ids:
        session.flush()
    return blocked_ids
