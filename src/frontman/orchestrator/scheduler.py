import asyncio
import uuid
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel, Field
from sqlalchemy.orm import Session, sessionmaker

from frontman.agents.context import ContextManager
from frontman.agents.contracts import ArtifactReference, ArtifactType
from frontman.agents.implementer import ImplementerAgent
from frontman.agents.security_reviewer import SecurityReviewerAgent
from frontman.agents.verifier import VerifierAgent
from frontman.db.repositories import ExecutionLogRepository, TaskRepository
from frontman.db.session import session_scope
from frontman.orchestrator.approvals import ApprovalManager
from frontman.orchestrator.artifacts import ArtifactService
from frontman.orchestrator.claiming import transition_task_status
from frontman.orchestrator.integrator import IntegrationCoordinator
from frontman.security.audit import SecurityAuditService
from frontman.workspace.worktree import GitWorktreeManager, WorktreeInfo


@dataclass(frozen=True, slots=True)
class _TaskSnapshot:
    id: uuid.UUID
    project_id: uuid.UUID
    title: str
    description: str
    acceptance_criteria: str
    status: str
    retry_count: int


@dataclass(frozen=True, slots=True)
class _TaskStepResult:
    task_id: uuid.UUID
    final_status: str
    high_risk_gate_id: uuid.UUID | None = None
    high_risk_reason: str | None = None


class TaskScheduleOutcome(BaseModel):
    project_id: uuid.UUID
    completed_task_ids: list[uuid.UUID] = Field(default_factory=list)
    failed_task_ids: list[uuid.UUID] = Field(default_factory=list)
    blocked_task_ids: list[uuid.UUID] = Field(default_factory=list)
    high_risk_gate_id: uuid.UUID | None = None
    high_risk_reason: str | None = None
    deadlock_detected: bool = False
    all_completed: bool = False


class TaskScheduler:
    """Coordinates dependency-aware parallel task execution inside isolated Git worktrees."""

    def __init__(
        self,
        *,
        session_factory: sessionmaker[Session],
        implementer: ImplementerAgent,
        verifier: VerifierAgent | None = None,
        security_reviewer: SecurityReviewerAgent | None = None,
        worktree_manager: GitWorktreeManager | None = None,
        integrator: IntegrationCoordinator | None = None,
        approval_manager: ApprovalManager | None = None,
        audit_service: SecurityAuditService | None = None,
        artifact_service: ArtifactService | None = None,
        context_manager: ContextManager | None = None,
        task_repo: TaskRepository | None = None,
        log_repo: ExecutionLogRepository | None = None,
        max_concurrency: int = 4,
        max_retries: int = 2,
    ) -> None:
        if max_concurrency < 1:
            raise ValueError("max_concurrency must be >= 1.")
        if max_retries < 0:
            raise ValueError("max_retries must be >= 0.")

        self._session_factory = session_factory
        self._implementer = implementer
        self._verifier = verifier or VerifierAgent()
        self._audit_service = audit_service
        self._security_reviewer = security_reviewer or SecurityReviewerAgent(
            audit_service=audit_service
        )
        self._worktree_mgr = worktree_manager or GitWorktreeManager()
        self._integrator = integrator or IntegrationCoordinator(
            worktree_mgr=self._worktree_mgr,
            security_reviewer=self._security_reviewer,
        )
        self._log_repo = log_repo or ExecutionLogRepository()
        self._approval_manager = approval_manager or ApprovalManager(
            audit_service=audit_service,
            log_repo=self._log_repo,
        )
        self._artifact_service = artifact_service
        self._context_manager = context_manager or ContextManager()
        self._task_repo = task_repo or TaskRepository()
        self._max_concurrency = max_concurrency
        self._max_retries = max_retries

    def _collect_artifact_refs(
        self,
        session: Session,
        project_id: uuid.UUID,
    ) -> list[ArtifactReference]:
        if self._artifact_service is None:
            return []
        refs: list[ArtifactReference] = []
        for art_type in (
            ArtifactType.REQUIREMENTS,
            ArtifactType.SPEC,
            ArtifactType.ARCHITECTURE,
            ArtifactType.TASK_PLAN,
        ):
            latest = self._artifact_service.get_latest(session, project_id, art_type)
            if latest is not None:
                refs.append(
                    ArtifactReference(
                        artifact_id=latest.id,
                        artifact_type=art_type,
                        version=latest.version,
                        checksum=latest.checksum,
                    )
                )
        return refs

    async def _prepare_task_worktree(
        self,
        task: _TaskSnapshot,
        *,
        repo_root: Path,
        integration_branch: str,
    ) -> WorktreeInfo:
        wt_info = await asyncio.to_thread(
            self._worktree_mgr.create_worktree,
            repo_root,
            str(task.id),
            integration_branch,
        )
        with session_scope(self._session_factory) as session:
            transition_task_status(
                session,
                task.id,
                expected_from="claimed",
                to_status="in_progress",
                branch_name=wt_info.branch_name,
                worktree_path=str(wt_info.path),
            )
            self._log_repo.append(
                session,
                project_id=task.project_id,
                task_id=task.id,
                agent_role="scheduler",
                action="task_worktree_prepared",
                status="in_progress",
                details={
                    "branch_name": wt_info.branch_name,
                    "worktree_path": str(wt_info.path),
                    "base_branch": integration_branch,
                },
            )
        return wt_info
