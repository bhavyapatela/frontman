import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from frontman.core.errors import DatabaseError, ValidationError
from frontman.db.models import (
    ApprovalGate,
    Artifact,
    Decision,
    DeliveryReport,
    ExecutionLog,
    Project,
    SecurityAuditLog,
    Task,
    TokenBudgetReservation,
    TokenUsage,
    WorkflowCheckpoint,
    WorkflowRun,
)


@dataclass(frozen=True, slots=True)
class OverviewAggregates:
    projects: list[Project]
    latest_runs_by_project: dict[uuid.UUID, WorkflowRun]
    task_counts_by_project: dict[uuid.UUID, dict[str, int]]
    pending_gates_by_project: dict[uuid.UUID, int]
    tokens_by_project: dict[uuid.UUID, int]
    cost_by_project: dict[uuid.UUID, Decimal]


class ProjectRepository:
    def create(
        self,
        session: Session,
        name: str,
        repo_path: str,
        lifecycle_stage: str = "init",
        token_budget: int = 100000,
    ) -> Project:
        project = Project(
            name=name,
            repo_path=repo_path,
            lifecycle_stage=lifecycle_stage,
            token_budget=token_budget,
        )
        session.add(project)
        session.flush()
        return project

    def get(self, session: Session, project_id: uuid.UUID) -> Project | None:
        return session.get(Project, project_id)

    def list_all(self, session: Session) -> list[Project]:
        stmt = select(Project).order_by(Project.created_at.asc())
        return list(session.scalars(stmt))

    def update_stage(
        self, session: Session, project_id: uuid.UUID, lifecycle_stage: str
    ) -> Project:
        project = session.get(Project, project_id)
        if project is None:
            raise DatabaseError(
                f"Project {project_id} not found.",
                code="PROJECT_NOT_FOUND",
                recoverable=False,
                context={"project_id": str(project_id)},
            )
        project.lifecycle_stage = lifecycle_stage
        session.flush()
        return project

    def get_overview_aggregates(self, session: Session) -> OverviewAggregates:
        projects = self.list_all(session)
        if not projects:
            return OverviewAggregates(
                projects=[],
                latest_runs_by_project={},
                task_counts_by_project={},
                pending_gates_by_project={},
                tokens_by_project={},
                cost_by_project={},
            )

        ranked_runs = select(
            WorkflowRun.id.label("run_id"),
            func.row_number()
            .over(
                partition_by=WorkflowRun.project_id,
                order_by=(WorkflowRun.started_at.desc(), WorkflowRun.id.desc()),
            )
            .label("rn"),
        ).subquery()
        latest_runs = list(
            session.scalars(
                select(WorkflowRun)
                .join(ranked_runs, WorkflowRun.id == ranked_runs.c.run_id)
                .where(ranked_runs.c.rn == 1)
            )
        )
        latest_runs_by_project: dict[uuid.UUID, WorkflowRun] = {}
        for run in latest_runs:
            existing = latest_runs_by_project.get(run.project_id)
            if existing is None or (run.started_at or datetime.min.replace(tzinfo=UTC)) >= (
                existing.started_at or datetime.min.replace(tzinfo=UTC)
            ):
                latest_runs_by_project[run.project_id] = run

        task_counts_by_project: dict[uuid.UUID, dict[str, int]] = {}
        task_rows = session.execute(
            select(Task.project_id, Task.status, func.count(Task.id)).group_by(
                Task.project_id, Task.status
            )
        ).all()
        for pid, status_val, count_val in task_rows:
            bucket = task_counts_by_project.setdefault(pid, {})
            bucket[str(status_val)] = int(count_val or 0)

        pending_gates_by_project: dict[uuid.UUID, int] = {}
        gate_rows = session.execute(
            select(ApprovalGate.project_id, func.count(ApprovalGate.id))
            .where(ApprovalGate.status == "pending")
            .group_by(ApprovalGate.project_id)
        ).all()
        for pid, count_val in gate_rows:
            pending_gates_by_project[pid] = int(count_val or 0)

        tokens_by_project: dict[uuid.UUID, int] = {}
        cost_by_project: dict[uuid.UUID, Decimal] = {}
        usage_rows = session.execute(
            select(
                TokenUsage.project_id,
                func.coalesce(func.sum(TokenUsage.prompt_tokens + TokenUsage.completion_tokens), 0),
                func.coalesce(func.sum(TokenUsage.cost_usd), Decimal("0.000000")),
            ).group_by(TokenUsage.project_id)
        ).all()
        for pid, tok_val, cost_val in usage_rows:
            tokens_by_project[pid] = int(tok_val or 0)
            cost_by_project[pid] = (
                cost_val
                if isinstance(cost_val, Decimal)
                else Decimal(str(cost_val))
                if cost_val is not None
                else Decimal("0.000000")
            )

        return OverviewAggregates(
            projects=projects,
            latest_runs_by_project=latest_runs_by_project,
            task_counts_by_project=task_counts_by_project,
            pending_gates_by_project=pending_gates_by_project,
            tokens_by_project=tokens_by_project,
            cost_by_project=cost_by_project,
        )


class ArtifactRepository:
    def create(
        self,
        session: Session,
        project_id: uuid.UUID,
        artifact_type: str,
        version: int,
        content: str,
        checksum: str,
        is_approved: bool = False,
    ) -> Artifact:
        artifact = Artifact(
            project_id=project_id,
            type=artifact_type,
            version=version,
            content=content,
            checksum=checksum,
            is_approved=is_approved,
        )
        session.add(artifact)
        session.flush()
        return artifact

    def get(self, session: Session, artifact_id: uuid.UUID) -> Artifact | None:
        return session.get(Artifact, artifact_id)

    def get_latest(
        self, session: Session, project_id: uuid.UUID, artifact_type: str
    ) -> Artifact | None:
        stmt = (
            select(Artifact)
            .where(Artifact.project_id == project_id, Artifact.type == artifact_type)
            .order_by(Artifact.version.desc())
            .limit(1)
        )
        return session.scalar(stmt)

    def get_next_version(self, session: Session, project_id: uuid.UUID, artifact_type: str) -> int:
        stmt = select(func.coalesce(func.max(Artifact.version), 0) + 1).where(
            Artifact.project_id == project_id,
            Artifact.type == artifact_type,
        )
        next_version = session.scalar(stmt)
        return int(next_version) if next_version is not None else 1

    def list_for_project(
        self,
        session: Session,
        project_id: uuid.UUID,
        *,
        artifact_type: str | None = None,
    ) -> list[Artifact]:
        stmt = select(Artifact).where(Artifact.project_id == project_id)
        if artifact_type is not None:
            stmt = stmt.where(Artifact.type == artifact_type)
        stmt = stmt.order_by(Artifact.type.asc(), Artifact.version.asc())
        return list(session.scalars(stmt))

    def mark_approved(
        self, session: Session, artifact_id: uuid.UUID, *, approved: bool = True
    ) -> Artifact:
        artifact = session.get(Artifact, artifact_id)
        if artifact is None:
            raise DatabaseError(
                f"Artifact {artifact_id} not found.",
                code="ARTIFACT_NOT_FOUND",
                recoverable=False,
                context={"artifact_id": str(artifact_id)},
            )
        artifact.is_approved = approved
        session.flush()
        return artifact


class TaskRepository:
    def create(
        self,
        session: Session,
        project_id: uuid.UUID,
        title: str,
        description: str,
        acceptance_criteria: str,
        token_budget: int = 20000,
    ) -> Task:
        task = Task(
            project_id=project_id,
            title=title,
            description=description,
            acceptance_criteria=acceptance_criteria,
            token_budget=token_budget,
        )
        session.add(task)
        session.flush()
        return task

    def get(self, session: Session, task_id: uuid.UUID) -> Task | None:
        return session.get(Task, task_id)

    def list_for_project(
        self,
        session: Session,
        project_id: uuid.UUID,
        *,
        status: str | None = None,
    ) -> list[Task]:
        stmt = select(Task).where(Task.project_id == project_id)
        if status is not None:
            stmt = stmt.where(Task.status == status)
        stmt = stmt.order_by(Task.created_at.asc())
        return list(session.scalars(stmt))

    def add_dependency(
        self,
        session: Session,
        task_id: uuid.UUID,
        depends_on_task_id: uuid.UUID,
    ) -> None:
        if task_id == depends_on_task_id:
            raise ValidationError(
                "A task cannot depend on itself.",
                code="SELF_DEPENDENCY",
                context={"task_id": str(task_id)},
            )
        task = session.get(Task, task_id)
        if task is None:
            raise DatabaseError(
                f"Task {task_id} not found.",
                code="TASK_NOT_FOUND",
                recoverable=False,
                context={"task_id": str(task_id)},
            )
        dep_task = session.get(Task, depends_on_task_id)
        if dep_task is None:
            raise DatabaseError(
                f"Dependency task {depends_on_task_id} not found.",
                code="TASK_NOT_FOUND",
                recoverable=False,
                context={"depends_on_task_id": str(depends_on_task_id)},
            )
        if dep_task not in task.dependencies:
            task.dependencies.append(dep_task)
            session.flush()

    def update_status(
        self,
        session: Session,
        task_id: uuid.UUID,
        status: str,
        *,
        branch_name: str | None = None,
        worktree_path: str | None = None,
        claimed_by: str | None = None,
        clear_claim: bool = False,
    ) -> Task:
        task = session.get(Task, task_id)
        if task is None:
            raise DatabaseError(
                f"Task {task_id} not found.",
                code="TASK_NOT_FOUND",
                recoverable=False,
                context={"task_id": str(task_id)},
            )
        task.status = status
        if branch_name is not None:
            task.branch_name = branch_name
        if worktree_path is not None:
            task.worktree_path = worktree_path
        if clear_claim:
            task.claimed_by = None
            task.claimed_at = None
        elif claimed_by is not None:
            task.claimed_by = claimed_by
        session.flush()
        return task

    def increment_retry(self, session: Session, task_id: uuid.UUID) -> Task:
        task = session.get(Task, task_id)
        if task is None:
            raise DatabaseError(
                f"Task {task_id} not found.",
                code="TASK_NOT_FOUND",
                recoverable=False,
                context={"task_id": str(task_id)},
            )
        task.retry_count += 1
        session.flush()
        return task


class ApprovalGateRepository:
    def create(
        self,
        session: Session,
        project_id: uuid.UUID,
        gate_type: str,
        task_id: uuid.UUID | None = None,
    ) -> ApprovalGate:
        gate = ApprovalGate(
            project_id=project_id,
            task_id=task_id,
            gate_type=gate_type,
        )
        session.add(gate)
        session.flush()
        return gate

    def get(self, session: Session, gate_id: uuid.UUID) -> ApprovalGate | None:
        return session.get(ApprovalGate, gate_id)

    def list_for_project(self, session: Session, project_id: uuid.UUID) -> list[ApprovalGate]:
        stmt = (
            select(ApprovalGate)
            .where(ApprovalGate.project_id == project_id)
            .order_by(ApprovalGate.created_at.asc())
        )
        return list(session.scalars(stmt))

    def list_pending(self, session: Session, project_id: uuid.UUID) -> list[ApprovalGate]:
        stmt = (
            select(ApprovalGate)
            .where(ApprovalGate.project_id == project_id, ApprovalGate.status == "pending")
            .order_by(ApprovalGate.created_at.asc())
        )
        return list(session.scalars(stmt))


class ExecutionLogRepository:
    def append(
        self,
        session: Session,
        project_id: uuid.UUID,
        agent_role: str,
        action: str,
        status: str,
        details: dict[str, Any] | None = None,
        task_id: uuid.UUID | None = None,
    ) -> ExecutionLog:
        log = ExecutionLog(
            project_id=project_id,
            task_id=task_id,
            agent_role=agent_role,
            action=action,
            status=status,
            details=details or {},
        )
        session.add(log)
        session.flush()
        return log

    def list_for_project(
        self,
        session: Session,
        project_id: uuid.UUID,
        *,
        limit: int | None = None,
    ) -> list[ExecutionLog]:
        stmt = (
            select(ExecutionLog)
            .where(ExecutionLog.project_id == project_id)
            .order_by(ExecutionLog.created_at.asc())
        )
        if limit is not None:
            stmt = stmt.limit(limit)
        return list(session.scalars(stmt))


class TokenUsageRepository:
    def record(
        self,
        session: Session,
        project_id: uuid.UUID,
        agent_role: str,
        provider: str,
        model: str,
        prompt_tokens: int,
        completion_tokens: int,
        status: str,
        cost_usd: Decimal | None = None,
        task_id: uuid.UUID | None = None,
    ) -> TokenUsage:
        usage = TokenUsage(
            project_id=project_id,
            task_id=task_id,
            agent_role=agent_role,
            provider=provider,
            model=model,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            cost_usd=cost_usd,
            status=status,
        )
        session.add(usage)
        session.flush()
        return usage

    def list_for_project(
        self,
        session: Session,
        project_id: uuid.UUID,
        *,
        task_id: uuid.UUID | None = None,
    ) -> list[TokenUsage]:
        stmt = select(TokenUsage).where(TokenUsage.project_id == project_id)
        if task_id is not None:
            stmt = stmt.where(TokenUsage.task_id == task_id)
        stmt = stmt.order_by(TokenUsage.created_at.asc())
        return list(session.scalars(stmt))

    def list_recent_for_project(
        self,
        session: Session,
        project_id: uuid.UUID,
        *,
        limit: int,
    ) -> list[TokenUsage]:
        stmt = (
            select(TokenUsage)
            .where(TokenUsage.project_id == project_id)
            .order_by(TokenUsage.created_at.desc())
            .limit(limit)
        )
        return list(reversed(list(session.scalars(stmt))))

    def sum_tokens_and_cost(
        self,
        session: Session,
        project_id: uuid.UUID,
        *,
        task_id: uuid.UUID | None = None,
    ) -> tuple[int, Decimal]:
        stmt = select(
            func.coalesce(func.sum(TokenUsage.prompt_tokens + TokenUsage.completion_tokens), 0),
            func.coalesce(func.sum(TokenUsage.cost_usd), Decimal("0.000000")),
        ).where(TokenUsage.project_id == project_id)
        if task_id is not None:
            stmt = stmt.where(TokenUsage.task_id == task_id)
        row = session.execute(stmt).one()
        total_tokens = int(row[0] or 0)
        raw_cost = row[1]
        total_cost = (
            raw_cost
            if isinstance(raw_cost, Decimal)
            else Decimal(str(raw_cost))
            if raw_cost is not None
            else Decimal("0.000000")
        )
        return total_tokens, total_cost


class DecisionRepository:
    def create(
        self,
        session: Session,
        project_id: uuid.UUID,
        title: str,
        decision: str,
        rationale: str,
    ) -> Decision:
        record = Decision(
            project_id=project_id,
            title=title,
            decision=decision,
            rationale=rationale,
        )
        session.add(record)
        session.flush()
        return record

    def get(self, session: Session, decision_id: uuid.UUID) -> Decision | None:
        return session.get(Decision, decision_id)

    def list_for_project(self, session: Session, project_id: uuid.UUID) -> list[Decision]:
        stmt = (
            select(Decision)
            .where(Decision.project_id == project_id)
            .order_by(Decision.created_at.asc())
        )
        return list(session.scalars(stmt))


class SecurityAuditLogRepository:
    def record(
        self,
        session: Session,
        project_id: uuid.UUID,
        event_type: str,
        severity: str,
        actor: str,
        decision: str,
        reason: str,
        *,
        task_id: uuid.UUID | None = None,
        details: dict[str, Any] | None = None,
    ) -> SecurityAuditLog:
        entry = SecurityAuditLog(
            project_id=project_id,
            task_id=task_id,
            event_type=event_type,
            severity=severity,
            actor=actor,
            decision=decision,
            reason=reason,
            details=details or {},
        )
        session.add(entry)
        session.flush()
        return entry

    def list_for_project(
        self,
        session: Session,
        project_id: uuid.UUID,
        *,
        severity: str | None = None,
        limit: int | None = None,
    ) -> list[SecurityAuditLog]:
        stmt = select(SecurityAuditLog).where(SecurityAuditLog.project_id == project_id)
        if severity is not None:
            stmt = stmt.where(SecurityAuditLog.severity == severity)
        stmt = stmt.order_by(SecurityAuditLog.created_at.asc())
        if limit is not None:
            stmt = stmt.limit(limit)
        return list(session.scalars(stmt))


class WorkflowRunRepository:
    def create(
        self,
        session: Session,
        project_id: uuid.UUID,
        raw_idea: str,
        *,
        current_stage: str = "init",
        status: str = "running",
        pending_gate_id: uuid.UUID | None = None,
    ) -> WorkflowRun:
        run = WorkflowRun(
            project_id=project_id,
            raw_idea=raw_idea,
            current_stage=current_stage,
            status=status,
            pending_gate_id=pending_gate_id,
        )
        session.add(run)
        session.flush()
        return run

    def get(self, session: Session, run_id: uuid.UUID) -> WorkflowRun | None:
        return session.get(WorkflowRun, run_id)

    def get_latest_for_project(self, session: Session, project_id: uuid.UUID) -> WorkflowRun | None:
        stmt = (
            select(WorkflowRun)
            .where(WorkflowRun.project_id == project_id)
            .order_by(WorkflowRun.started_at.desc())
            .limit(1)
        )
        return session.scalar(stmt)

    def list_for_project(self, session: Session, project_id: uuid.UUID) -> list[WorkflowRun]:
        stmt = (
            select(WorkflowRun)
            .where(WorkflowRun.project_id == project_id)
            .order_by(WorkflowRun.started_at.asc())
        )
        return list(session.scalars(stmt))

    def update_state(
        self,
        session: Session,
        run_id: uuid.UUID,
        *,
        current_stage: str | None = None,
        status: str | None = None,
        pending_gate_id: uuid.UUID | None = None,
        clear_pending_gate: bool = False,
        last_error: str | None = None,
        clear_last_error: bool = False,
        completed_at: datetime | None = None,
    ) -> WorkflowRun:
        run = session.get(WorkflowRun, run_id)
        if run is None:
            raise DatabaseError(
                f"WorkflowRun {run_id} not found.",
                code="WORKFLOW_RUN_NOT_FOUND",
                recoverable=False,
                context={"run_id": str(run_id)},
            )
        if current_stage is not None:
            run.current_stage = current_stage
        if status is not None:
            run.status = status
        if clear_pending_gate:
            run.pending_gate_id = None
        elif pending_gate_id is not None:
            run.pending_gate_id = pending_gate_id
        if clear_last_error:
            run.last_error = None
        elif last_error is not None:
            run.last_error = last_error
        if completed_at is not None:
            run.completed_at = completed_at
        session.flush()
        return run


class WorkflowCheckpointRepository:
    def create(
        self,
        session: Session,
        run_id: uuid.UUID,
        project_id: uuid.UUID,
        step_index: int,
        stage: str,
        state_payload: dict[str, Any],
        checksum: str,
    ) -> WorkflowCheckpoint:
        checkpoint = WorkflowCheckpoint(
            run_id=run_id,
            project_id=project_id,
            step_index=step_index,
            stage=stage,
            state_payload=state_payload,
            checksum=checksum,
        )
        session.add(checkpoint)
        session.flush()
        return checkpoint

    def get(self, session: Session, checkpoint_id: uuid.UUID) -> WorkflowCheckpoint | None:
        return session.get(WorkflowCheckpoint, checkpoint_id)

    def get_latest_for_run(self, session: Session, run_id: uuid.UUID) -> WorkflowCheckpoint | None:
        stmt = (
            select(WorkflowCheckpoint)
            .where(WorkflowCheckpoint.run_id == run_id)
            .order_by(WorkflowCheckpoint.step_index.desc())
            .limit(1)
        )
        return session.scalar(stmt)

    def get_latest_for_project(
        self, session: Session, project_id: uuid.UUID
    ) -> WorkflowCheckpoint | None:
        stmt = (
            select(WorkflowCheckpoint)
            .where(WorkflowCheckpoint.project_id == project_id)
            .order_by(WorkflowCheckpoint.created_at.desc(), WorkflowCheckpoint.step_index.desc())
            .limit(1)
        )
        return session.scalar(stmt)

    def get_next_step_index(self, session: Session, run_id: uuid.UUID) -> int:
        stmt = select(func.coalesce(func.max(WorkflowCheckpoint.step_index), -1) + 1).where(
            WorkflowCheckpoint.run_id == run_id
        )
        next_step = session.scalar(stmt)
        return int(next_step) if next_step is not None else 0

    def list_for_run(self, session: Session, run_id: uuid.UUID) -> list[WorkflowCheckpoint]:
        stmt = (
            select(WorkflowCheckpoint)
            .where(WorkflowCheckpoint.run_id == run_id)
            .order_by(WorkflowCheckpoint.step_index.asc())
        )
        return list(session.scalars(stmt))

    def list_for_project(
        self,
        session: Session,
        project_id: uuid.UUID,
        *,
        run_id: uuid.UUID | None = None,
        limit: int = 100,
    ) -> list[WorkflowCheckpoint]:
        if limit < 1:
            raise ValidationError(
                "limit must be >= 1.",
                code="INVALID_LIMIT",
                context={"limit": limit},
            )
        stmt = select(WorkflowCheckpoint).where(WorkflowCheckpoint.project_id == project_id)
        if run_id is not None:
            stmt = stmt.where(WorkflowCheckpoint.run_id == run_id)
        stmt = stmt.order_by(
            WorkflowCheckpoint.created_at.asc(),
            WorkflowCheckpoint.step_index.asc(),
        ).limit(limit)
        return list(session.scalars(stmt))


class DeliveryReportRepository:
    def create(
        self,
        session: Session,
        project_id: uuid.UUID,
        summary: str,
        total_tasks: int,
        completed_tasks: int,
        total_tokens: int,
        estimated_cost_usd: Decimal,
        report_payload: dict[str, Any],
        checksum: str,
        *,
        run_id: uuid.UUID | None = None,
        artifact_id: uuid.UUID | None = None,
        approved_at: datetime | None = None,
    ) -> DeliveryReport:
        report = DeliveryReport(
            project_id=project_id,
            run_id=run_id,
            artifact_id=artifact_id,
            summary=summary,
            total_tasks=total_tasks,
            completed_tasks=completed_tasks,
            total_tokens=total_tokens,
            estimated_cost_usd=estimated_cost_usd,
            report_payload=report_payload,
            checksum=checksum,
            approved_at=approved_at,
        )
        session.add(report)
        session.flush()
        return report

    def get(self, session: Session, report_id: uuid.UUID) -> DeliveryReport | None:
        return session.get(DeliveryReport, report_id)

    def get_latest_for_project(
        self, session: Session, project_id: uuid.UUID
    ) -> DeliveryReport | None:
        stmt = (
            select(DeliveryReport)
            .where(DeliveryReport.project_id == project_id)
            .order_by(DeliveryReport.created_at.desc())
            .limit(1)
        )
        return session.scalar(stmt)

    def list_for_project(self, session: Session, project_id: uuid.UUID) -> list[DeliveryReport]:
        stmt = (
            select(DeliveryReport)
            .where(DeliveryReport.project_id == project_id)
            .order_by(DeliveryReport.created_at.asc())
        )
        return list(session.scalars(stmt))

    def mark_approved(
        self,
        session: Session,
        report_id: uuid.UUID,
        *,
        approved_at: datetime | None = None,
    ) -> DeliveryReport:
        report = session.get(DeliveryReport, report_id)
        if report is None:
            raise DatabaseError(
                f"DeliveryReport {report_id} not found.",
                code="DELIVERY_REPORT_NOT_FOUND",
                recoverable=False,
                context={"report_id": str(report_id)},
            )
        report.approved_at = approved_at if approved_at is not None else datetime.now(UTC)
        session.flush()
        return report


class TokenBudgetReservationRepository:
    def create(
        self,
        session: Session,
        project_id: uuid.UUID,
        estimated_tokens: int,
        *,
        task_id: uuid.UUID | None = None,
        status: str = "reserved",
    ) -> TokenBudgetReservation:
        reservation = TokenBudgetReservation(
            project_id=project_id,
            task_id=task_id,
            estimated_tokens=estimated_tokens,
            status=status,
        )
        session.add(reservation)
        session.flush()
        return reservation

    def get(self, session: Session, reservation_id: uuid.UUID) -> TokenBudgetReservation | None:
        return session.get(TokenBudgetReservation, reservation_id)

    def list_active_for_project(
        self, session: Session, project_id: uuid.UUID
    ) -> list[TokenBudgetReservation]:
        stmt = (
            select(TokenBudgetReservation)
            .where(
                TokenBudgetReservation.project_id == project_id,
                TokenBudgetReservation.status == "reserved",
            )
            .order_by(TokenBudgetReservation.created_at.asc())
        )
        return list(session.scalars(stmt))

    def sum_reserved_tokens(
        self,
        session: Session,
        project_id: uuid.UUID,
        *,
        task_id: uuid.UUID | None = None,
    ) -> int:
        stmt = select(func.coalesce(func.sum(TokenBudgetReservation.estimated_tokens), 0)).where(
            TokenBudgetReservation.project_id == project_id,
            TokenBudgetReservation.status == "reserved",
        )
        if task_id is not None:
            stmt = stmt.where(TokenBudgetReservation.task_id == task_id)
        total = session.scalar(stmt)
        return int(total or 0)

    def reconcile(
        self,
        session: Session,
        reservation_id: uuid.UUID,
        actual_tokens: int,
    ) -> TokenBudgetReservation:
        reservation = session.get(TokenBudgetReservation, reservation_id)
        if reservation is None:
            raise DatabaseError(
                f"TokenBudgetReservation {reservation_id} not found.",
                code="BUDGET_RESERVATION_NOT_FOUND",
                recoverable=False,
                context={"reservation_id": str(reservation_id)},
            )
        reservation.actual_tokens = actual_tokens
        reservation.status = "reconciled"
        session.flush()
        return reservation

    def release(
        self,
        session: Session,
        reservation_id: uuid.UUID,
    ) -> TokenBudgetReservation:
        reservation = session.get(TokenBudgetReservation, reservation_id)
        if reservation is None:
            raise DatabaseError(
                f"TokenBudgetReservation {reservation_id} not found.",
                code="BUDGET_RESERVATION_NOT_FOUND",
                recoverable=False,
                context={"reservation_id": str(reservation_id)},
            )
        reservation.status = "released"
        session.flush()
        return reservation
