import uuid
from datetime import UTC, datetime

from sqlalchemy import and_, exists, select
from sqlalchemy.orm import Session

from frontman.db.models import Task, task_dependencies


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
