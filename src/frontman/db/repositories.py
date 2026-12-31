import uuid
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from frontman.core.errors import DatabaseError
from frontman.db.models import ApprovalGate, Artifact, ExecutionLog, Project, Task, TokenUsage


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

    def list_for_project(self, session: Session, project_id: uuid.UUID) -> list[ExecutionLog]:
        stmt = (
            select(ExecutionLog)
            .where(ExecutionLog.project_id == project_id)
            .order_by(ExecutionLog.created_at.asc())
        )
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
