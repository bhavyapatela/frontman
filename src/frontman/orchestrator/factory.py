import hashlib
import hmac
import json
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from types import TracebackType
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy.orm import Session, sessionmaker

from frontman.agents.architect import ArchitectAgent
from frontman.agents.contracts import (
    AgentContext,
    ArtifactReference,
    ArtifactType,
    DeliveryReportInput,
    VerificationDecision,
)
from frontman.agents.delivery_coordinator import DeliveryCoordinatorAgent
from frontman.agents.implementer import ImplementerAgent
from frontman.agents.planner import PlannerAgent
from frontman.agents.security_reviewer import SecurityReviewerAgent
from frontman.agents.task_planner import TaskPlannerAgent
from frontman.agents.verifier import VerifierAgent
from frontman.core.config import Settings, load_settings
from frontman.core.errors import DatabaseError, RecoveryError, WorkflowError
from frontman.db.models import ApprovalGate, Artifact, Project, Task
from frontman.db.repositories import (
    ApprovalGateRepository,
    ArtifactRepository,
    DeliveryReportRepository,
    ExecutionLogRepository,
    ProjectRepository,
    SecurityAuditLogRepository,
    TaskRepository,
    TokenUsageRepository,
    WorkflowCheckpointRepository,
    WorkflowRunRepository,
)
from frontman.db.session import DatabaseSessionManager, session_scope
from frontman.llm.budget import BudgetedLLMClient, SQLTokenBudgetStore, TokenBudgetStore
from frontman.llm.circuit_breaker import CircuitBreaker
from frontman.llm.cost import CostEstimator
from frontman.llm.groq_adapter import GroqAdapter
from frontman.llm.mock_provider import DeterministicMockProvider
from frontman.llm.provider import LLMProvider
from frontman.orchestrator.approvals import ApprovalError, ApprovalManager, GateType
from frontman.orchestrator.artifacts import ArtifactService
from frontman.orchestrator.claiming import transition_task_status
from frontman.orchestrator.graph import PAUSABLE_GATES, TERMINAL_STAGES
from frontman.orchestrator.integrator import IntegrationCoordinator, IntegrationResult
from frontman.orchestrator.recovery import RecoveryManager, RecoveryPlan
from frontman.orchestrator.scheduler import TaskScheduler
from frontman.orchestrator.state import (
    WorkflowStage,
    WorkflowState,
    compute_checkpoint_checksum,
)
from frontman.orchestrator.workflow import FrontmanWorkflow
from frontman.security.audit import SecurityAuditService
from frontman.verification.runner import VerificationRunner
from frontman.workspace.manager import WorkspaceManager
from frontman.workspace.runner import CommandRunner
from frontman.workspace.worktree import GitWorktreeManager


class ProjectSummary(BaseModel):
    id: uuid.UUID
    name: str
    repo_path: str
    lifecycle_stage: str
    token_budget: int
    created_at: datetime
    updated_at: datetime


class GateSummary(BaseModel):
    id: uuid.UUID
    project_id: uuid.UUID
    task_id: uuid.UUID | None = None
    gate_type: str
    status: str
    feedback: str | None = None
    resolved_at: datetime | None = None
    created_at: datetime


class TaskSummary(BaseModel):
    id: uuid.UUID
    project_id: uuid.UUID
    title: str
    status: str
    branch_name: str | None = None
    worktree_path: str | None = None
    retry_count: int = 0
    depends_on: list[uuid.UUID] = Field(default_factory=list)


class ArtifactSummary(BaseModel):
    id: uuid.UUID
    project_id: uuid.UUID
    type: str
    version: int
    checksum: str
    is_approved: bool
    integrity_valid: bool | None = None
    created_at: datetime


class ArtifactDetail(ArtifactSummary):
    content: str


class CheckpointSummary(BaseModel):
    id: uuid.UUID
    run_id: uuid.UUID
    project_id: uuid.UUID
    step_index: int
    stage: str
    checksum: str
    created_at: datetime


class TokenUsageSummary(BaseModel):
    id: uuid.UUID
    project_id: uuid.UUID
    task_id: uuid.UUID | None = None
    agent_role: str
    provider: str
    model: str
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    cost_usd: Decimal | None = None
    status: str
    created_at: datetime


class LogEntrySummary(BaseModel):
    id: uuid.UUID
    project_id: uuid.UUID
    task_id: uuid.UUID | None = None
    category: str
    actor: str
    action_or_event: str
    status_or_decision: str
    severity: str | None = None
    details: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class ProjectInspection(BaseModel):
    project: ProjectSummary
    run_id: uuid.UUID | None = None
    current_stage: str
    run_status: str | None = None
    pending_gate_id: uuid.UUID | None = None
    pending_gates: list[GateSummary] = Field(default_factory=list)
    task_counts: dict[str, int] = Field(default_factory=dict)
    total_tasks: int = 0
    completed_tasks: int = 0
    artifacts: list[ArtifactSummary] = Field(default_factory=list)
    total_tokens: int = 0
    cost_usd: Decimal = Decimal("0.000000")
    last_error: str | None = None


class WorkflowProgress(BaseModel):
    project_id: uuid.UUID
    run_id: uuid.UUID | None = None
    stage: WorkflowStage
    status: str
    pending_gate_id: uuid.UUID | None = None
    active_task_ids: list[uuid.UUID] = Field(default_factory=list)
    artifact_ids: dict[str, uuid.UUID] = Field(default_factory=dict)
    high_risk_reason: str | None = None
    last_error: str | None = None


class DeliveryOutcome(BaseModel):
    project_id: uuid.UUID
    delivered: bool
    delivery_report_id: uuid.UUID | None = None
    artifact_id: uuid.UUID | None = None
    summary: str
    total_tasks: int = 0
    completed_tasks: int = 0
    total_tokens: int = 0
    estimated_cost_usd: Decimal = Decimal("0.000000")
    integration_result: IntegrationResult | None = None


class _InMemoryBudgetStore:
    """Lightweight fallback budget store for unit tests without budget table setup."""

    def reserve(
        self,
        *,
        project_id: uuid.UUID,
        task_id: uuid.UUID | None,
        estimated_tokens: int,
    ) -> uuid.UUID:
        _ = (project_id, task_id, estimated_tokens)
        return uuid.uuid4()

    def reconcile(
        self,
        *,
        reservation_id: uuid.UUID,
        actual_tokens: int,
        usage_estimated: bool,
    ) -> None:
        _ = (reservation_id, actual_tokens, usage_estimated)

    def release(self, *, reservation_id: uuid.UUID) -> None:
        _ = reservation_id


class FactoryOrchestrator:
    """Local-first factory coordinator uniting persistence, agents, safety, and Git workflows."""

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        session_manager: DatabaseSessionManager | None = None,
        session_factory: sessionmaker[Session] | None = None,
        llm_provider: LLMProvider | None = None,
        budget_store: TokenBudgetStore | None = None,
        cost_estimator: CostEstimator | None = None,
        artifact_service: ArtifactService | None = None,
        approval_manager: ApprovalManager | None = None,
        audit_service: SecurityAuditService | None = None,
        worktree_manager: GitWorktreeManager | None = None,
        command_runner: CommandRunner | None = None,
        verification_runner: VerificationRunner | None = None,
        recovery_manager: RecoveryManager | None = None,
        integrator: IntegrationCoordinator | None = None,
        circuit_breaker: CircuitBreaker | None = None,
        use_mock_llm: bool = False,
        record_token_usage: bool = True,
    ) -> None:
        self._owns_session_manager = False
        self._session_manager = session_manager
        if session_factory is not None:
            self._session_factory = session_factory
            resolved_settings = settings
        elif session_manager is not None:
            self._session_factory = session_manager.session_factory
            resolved_settings = settings
        else:
            resolved_settings = settings or load_settings()
            self._session_manager = DatabaseSessionManager(resolved_settings.database_url)
            self._session_factory = self._session_manager.session_factory
            self._owns_session_manager = True

        self._settings = resolved_settings
        self._project_repo = ProjectRepository()
        self._artifact_repo = ArtifactRepository()
        self._task_repo = TaskRepository()
        self._gate_repo = ApprovalGateRepository()
        self._log_repo = ExecutionLogRepository()
        self._security_log_repo = SecurityAuditLogRepository()
        self._token_usage_repo = TokenUsageRepository()
        self._run_repo = WorkflowRunRepository()
        self._checkpoint_repo = WorkflowCheckpointRepository()
        self._delivery_repo = DeliveryReportRepository()

        self._cost_estimator = cost_estimator or CostEstimator()
        self._audit_service = audit_service or SecurityAuditService(
            repository=self._security_log_repo
        )
        self._artifact_service = artifact_service or ArtifactService(repository=self._artifact_repo)
        self._approval_manager = approval_manager or ApprovalManager(
            audit_service=self._audit_service,
            log_repo=self._log_repo,
        )
        self._worktree_mgr = worktree_manager or GitWorktreeManager()
        self._workspace_mgr = WorkspaceManager()
        self._command_runner = command_runner or CommandRunner()
        self._verification_runner = verification_runner or VerificationRunner(
            command_runner=self._command_runner,
            use_docker_isolation=(
                resolved_settings.docker_isolation_enabled
                if resolved_settings is not None
                else False
            ),
        )
        self._security_reviewer = SecurityReviewerAgent(
            audit_service=self._audit_service,
            workspace_manager=self._workspace_mgr,
        )
        self._integrator = integrator or IntegrationCoordinator(
            worktree_mgr=self._worktree_mgr,
            verifier=self._verification_runner,
            security_reviewer=self._security_reviewer,
            approval_manager=self._approval_manager,
        )
        self._recovery_manager = recovery_manager or RecoveryManager(
            worktree_mgr=self._worktree_mgr,
            project_repo=self._project_repo,
            task_repo=self._task_repo,
            run_repo=self._run_repo,
            checkpoint_repo=self._checkpoint_repo,
            log_repo=self._log_repo,
        )

        if llm_provider is not None:
            provider: LLMProvider = llm_provider
            resolved_circuit_breaker = circuit_breaker
        elif use_mock_llm or (resolved_settings is not None and resolved_settings.use_mock_llm):
            provider = DeterministicMockProvider()
            resolved_circuit_breaker = circuit_breaker
        else:
            active_settings = resolved_settings or load_settings()
            resolved_circuit_breaker = circuit_breaker or CircuitBreaker(provider_name="groq")
            provider = GroqAdapter(
                api_key=active_settings.groq_api_key,
                default_model=active_settings.groq_default_model,
                max_retries=active_settings.llm_max_retries,
                timeout_seconds=active_settings.llm_timeout_seconds,
                base_backoff_seconds=active_settings.llm_base_backoff_seconds,
                circuit_breaker=None,
            )
        self._llm_provider = provider
        self._circuit_breaker = resolved_circuit_breaker

        resolved_budget_store = budget_store or SQLTokenBudgetStore(self._session_factory)
        self._budgeted_client = BudgetedLLMClient(
            provider,
            resolved_budget_store,
            cost_estimator=self._cost_estimator,
            usage_recorder=self._record_token_usage if record_token_usage else None,
            circuit_breaker=self._circuit_breaker,
        )

        self._planner = PlannerAgent(self._budgeted_client)
        self._architect = ArchitectAgent(self._budgeted_client)
        self._task_planner = TaskPlannerAgent(self._budgeted_client)
        self._implementer = ImplementerAgent(
            self._budgeted_client,
            workspace_manager=self._workspace_mgr,
            worktree_manager=self._worktree_mgr,
            command_runner=self._command_runner,
        )
        self._verifier = VerifierAgent(self._verification_runner)
        self._delivery_coordinator = DeliveryCoordinatorAgent(self._budgeted_client)

        default_concurrency = (
            resolved_settings.max_concurrency if resolved_settings is not None else 4
        )
        self._scheduler = TaskScheduler(
            session_factory=self._session_factory,
            implementer=self._implementer,
            verifier=self._verifier,
            security_reviewer=self._security_reviewer,
            worktree_manager=self._worktree_mgr,
            integrator=self._integrator,
            approval_manager=self._approval_manager,
            audit_service=self._audit_service,
            artifact_service=self._artifact_service,
            task_repo=self._task_repo,
            log_repo=self._log_repo,
            max_concurrency=default_concurrency,
        )

        self._workflow = FrontmanWorkflow(
            self._planner,
            self._architect,
            self._task_planner,
            session_factory=self._session_factory,
            artifact_service=self._artifact_service,
            approval_manager=self._approval_manager,
            audit_service=self._audit_service,
            run_repo=self._run_repo,
            checkpoint_repo=self._checkpoint_repo,
            task_repo=self._task_repo,
            project_repo=self._project_repo,
            log_repo=self._log_repo,
            scheduler=self._scheduler,
            integrator=self._integrator,
            delivery_coordinator=self._delivery_coordinator,
            security_reviewer=self._security_reviewer,
        )

    @classmethod
    def for_testing(
        cls,
        *,
        session_factory: sessionmaker[Session],
        llm_provider: LLMProvider | None = None,
        verification_runner: VerificationRunner | None = None,
        worktree_manager: GitWorktreeManager | None = None,
        command_runner: CommandRunner | None = None,
        audit_service: SecurityAuditService | None = None,
        artifact_service: ArtifactService | None = None,
        approval_manager: ApprovalManager | None = None,
        circuit_breaker: CircuitBreaker | None = None,
        use_budget_store: bool = True,
        record_token_usage: bool = True,
    ) -> "FactoryOrchestrator":
        return cls(
            session_factory=session_factory,
            llm_provider=llm_provider or DeterministicMockProvider(),
            budget_store=None if use_budget_store else _InMemoryBudgetStore(),
            verification_runner=verification_runner,
            worktree_manager=worktree_manager,
            command_runner=command_runner,
            audit_service=audit_service,
            artifact_service=artifact_service,
            approval_manager=approval_manager,
            circuit_breaker=circuit_breaker,
            use_mock_llm=True,
            record_token_usage=record_token_usage,
        )

    def circuit_breaker_status(self) -> dict[str, Any]:
        if self._circuit_breaker is None:
            return {
                "enabled": False,
                "state": "disabled",
                "failure_count": 0,
                "failure_threshold": None,
                "recovery_timeout_seconds": None,
            }
        return {
            "enabled": True,
            "state": self._circuit_breaker.state.value,
            "failure_count": self._circuit_breaker.failure_count,
            "failure_threshold": self._circuit_breaker.failure_threshold,
            "recovery_timeout_seconds": self._circuit_breaker.recovery_timeout_seconds,
        }

    @contextmanager
    def _session(self) -> Iterator[Session]:
        with session_scope(self._session_factory) as session:
            yield session

    def _record_token_usage(
        self,
        *,
        project_id: uuid.UUID,
        task_id: uuid.UUID | None,
        agent_role: str,
        provider: str,
        model: str,
        prompt_tokens: int,
        completion_tokens: int,
        cost_usd: Decimal | None,
        status: str,
    ) -> None:
        with self._session() as session:
            self._token_usage_repo.record(
                session,
                project_id=project_id,
                task_id=task_id,
                agent_role=agent_role,
                provider=provider,
                model=model,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                status=status,
                cost_usd=cost_usd,
            )

    def close(self) -> None:
        if self._owns_session_manager and self._session_manager is not None:
            self._session_manager.dispose()

    def __enter__(self) -> "FactoryOrchestrator":
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        self.close()

    @staticmethod
    def _compute_report_checksum(payload: dict[str, Any]) -> str:
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
        return f"sha256:{hashlib.sha256(canonical.encode('utf-8')).hexdigest()}"

    @staticmethod
    def _utcnow() -> datetime:
        return datetime.now(UTC)

    def _to_project_summary(self, project: Project) -> ProjectSummary:
        now = self._utcnow()
        return ProjectSummary(
            id=project.id,
            name=project.name,
            repo_path=project.repo_path,
            lifecycle_stage=project.lifecycle_stage,
            token_budget=project.token_budget,
            created_at=project.created_at or now,
            updated_at=project.updated_at or now,
        )

    def _to_gate_summary(self, gate: ApprovalGate) -> GateSummary:
        return GateSummary(
            id=gate.id,
            project_id=gate.project_id,
            task_id=gate.task_id,
            gate_type=gate.gate_type,
            status=gate.status,
            feedback=gate.feedback,
            resolved_at=gate.resolved_at,
            created_at=gate.created_at or self._utcnow(),
        )

    def _to_task_summary(self, task: Task) -> TaskSummary:
        return TaskSummary(
            id=task.id,
            project_id=task.project_id,
            title=task.title,
            status=task.status,
            branch_name=task.branch_name,
            worktree_path=task.worktree_path,
            retry_count=task.retry_count,
            depends_on=[dep.id for dep in task.dependencies],
        )

    def _to_artifact_summary(
        self,
        artifact: Artifact,
        *,
        verify_checksum: bool = False,
    ) -> ArtifactSummary:
        integrity = self._artifact_service.verify_integrity(artifact) if verify_checksum else None
        return ArtifactSummary(
            id=artifact.id,
            project_id=artifact.project_id,
            type=artifact.type,
            version=artifact.version,
            checksum=artifact.checksum,
            is_approved=artifact.is_approved,
            integrity_valid=integrity,
            created_at=artifact.created_at or self._utcnow(),
        )

    def _require_project(self, session: Session, project_id: uuid.UUID) -> Project:
        project = self._project_repo.get(session, project_id)
        if project is None:
            raise DatabaseError(
                f"Project {project_id} not found.",
                code="PROJECT_NOT_FOUND",
                recoverable=False,
                context={"project_id": str(project_id)},
            )
        return project

    def create_project(
        self,
        name: str,
        repo_path: str | Path,
        token_budget: int | None = None,
    ) -> ProjectSummary:
        effective_budget = (
            token_budget
            if token_budget is not None
            else (self._settings.default_token_budget if self._settings is not None else 100_000)
        )
        with self._session() as session:
            project = self._project_repo.create(
                session,
                name=name,
                repo_path=str(Path(repo_path).resolve()),
                lifecycle_stage=WorkflowStage.INIT.value,
                token_budget=effective_budget,
            )
            return self._to_project_summary(project)

    def list_projects(self) -> list[ProjectSummary]:
        with self._session() as session:
            return [self._to_project_summary(p) for p in self._project_repo.list_all(session)]

    def inspect_project(self, project_id: uuid.UUID) -> ProjectInspection:
        with self._session() as session:
            project = self._require_project(session, project_id)
            run = self._run_repo.get_latest_for_project(session, project_id)
            tasks = self._task_repo.list_for_project(session, project_id)
            artifacts = self._artifact_repo.list_for_project(session, project_id)
            pending_gates = self._gate_repo.list_pending(session, project_id)
            total_tokens, cost_usd = self._token_usage_repo.sum_tokens_and_cost(session, project_id)

            task_counts: dict[str, int] = {}
            for task in tasks:
                task_counts[task.status] = task_counts.get(task.status, 0) + 1

            return ProjectInspection(
                project=self._to_project_summary(project),
                run_id=run.id if run is not None else None,
                current_stage=run.current_stage if run is not None else project.lifecycle_stage,
                run_status=run.status if run is not None else None,
                pending_gate_id=run.pending_gate_id if run is not None else None,
                pending_gates=[self._to_gate_summary(g) for g in pending_gates],
                task_counts=task_counts,
                total_tasks=len(tasks),
                completed_tasks=task_counts.get("completed", 0),
                artifacts=[self._to_artifact_summary(a) for a in artifacts],
                total_tokens=total_tokens,
                cost_usd=cost_usd,
                last_error=run.last_error if run is not None else None,
            )

    @staticmethod
    def _status_for_stage(stage: WorkflowStage) -> str:
        if stage in PAUSABLE_GATES:
            return "waiting_approval"
        if stage == WorkflowStage.DELIVERED:
            return "completed"
        if stage == WorkflowStage.FAILED:
            return "failed"
        if stage == WorkflowStage.BLOCKED:
            return "blocked"
        return "running"

    def _to_progress(self, state: WorkflowState) -> WorkflowProgress:
        return WorkflowProgress(
            project_id=state.project_id,
            run_id=state.run_id,
            stage=state.stage,
            status=self._status_for_stage(state.stage),
            pending_gate_id=state.pending_gate_id,
            active_task_ids=list(state.active_task_ids),
            artifact_ids=dict(state.artifact_ids),
            high_risk_reason=state.high_risk_reason,
            last_error=state.last_error,
        )

    def _load_workflow_state(self, session: Session, project_id: uuid.UUID) -> WorkflowState:
        self._require_project(session, project_id)
        run = self._run_repo.get_latest_for_project(session, project_id)
        if run is None:
            raise WorkflowError(
                f"No workflow run found for project {project_id}; call submit_idea first.",
                code="WORKFLOW_RUN_NOT_FOUND",
                context={"project_id": str(project_id)},
            )
        checkpoint = self._checkpoint_repo.get_latest_for_run(
            session, run.id
        ) or self._checkpoint_repo.get_latest_for_project(session, project_id)

        if checkpoint is not None:
            expected = compute_checkpoint_checksum(checkpoint.state_payload)
            if not checkpoint.checksum or not hmac.compare_digest(checkpoint.checksum, expected):
                raise RecoveryError(
                    "Workflow checkpoint checksum verification failed.",
                    code="CHECKPOINT_CHECKSUM_MISMATCH",
                    context={"project_id": str(project_id), "checkpoint_id": str(checkpoint.id)},
                )
            state = WorkflowState.from_checkpoint_payload(checkpoint.state_payload)
            if state.run_id is None:
                state.run_id = run.id
            return state

        return WorkflowState(
            project_id=project_id,
            run_id=run.id,
            raw_idea=run.raw_idea,
            stage=WorkflowStage(run.current_stage),
            pending_gate_id=run.pending_gate_id,
            last_error=run.last_error,
        )

    def _persist_state(self, state: WorkflowState) -> None:
        payload = state.to_checkpoint_payload()
        checksum = compute_checkpoint_checksum(payload)
        with self._session() as session:
            if state.run_id is not None:
                completed_at = self._utcnow() if state.stage in TERMINAL_STAGES else None
                self._run_repo.update_state(
                    session,
                    state.run_id,
                    current_stage=state.stage.value,
                    status=self._status_for_stage(state.stage),
                    pending_gate_id=state.pending_gate_id,
                    clear_pending_gate=state.pending_gate_id is None,
                    last_error=state.last_error,
                    clear_last_error=state.last_error is None,
                    completed_at=completed_at,
                )
                step_idx = self._checkpoint_repo.get_next_step_index(session, state.run_id)
                self._checkpoint_repo.create(
                    session,
                    run_id=state.run_id,
                    project_id=state.project_id,
                    step_index=step_idx,
                    stage=state.stage.value,
                    state_payload=payload,
                    checksum=checksum,
                )
            self._project_repo.update_stage(session, state.project_id, state.stage.value)

    async def submit_idea(self, project_id: uuid.UUID, raw_idea: str) -> WorkflowProgress:
        if not raw_idea.strip():
            raise WorkflowError(
                "raw_idea must not be empty.",
                code="EMPTY_IDEA",
                context={"project_id": str(project_id)},
            )
        with self._session() as session:
            self._require_project(session, project_id)

        state = WorkflowState(project_id=project_id, raw_idea=raw_idea)
        updated = await self._workflow.step(state, raw_idea=raw_idea)
        return self._to_progress(updated)

    async def run_project(
        self,
        project_id: uuid.UUID,
        *,
        max_concurrency: int = 4,
    ) -> WorkflowProgress:
        with self._session() as session:
            project = self._require_project(session, project_id)
            repo_path = Path(project.repo_path)
            state = self._load_workflow_state(session, project_id)

        while state.stage not in TERMINAL_STAGES:
            if state.stage in PAUSABLE_GATES:
                if state.pending_gate_id is None:
                    break
                with self._session() as session:
                    gate = self._approval_manager.get_gate(session, state.pending_gate_id)
                    gate_status = gate.status if gate is not None else None
                    gate_feedback = gate.feedback if gate is not None else None
                if gate_status == "pending" or gate_status is None:
                    break
                state = self._workflow.apply_gate_decision(
                    state,
                    approved=(gate_status == "approved"),
                    feedback=gate_feedback,
                )
                continue

            if state.stage in {
                WorkflowStage.INIT,
                WorkflowStage.PLANNING,
                WorkflowStage.TASK_PLANNING,
            }:
                state = await self._workflow.step(state)
                continue

            if state.stage in {
                WorkflowStage.DISPATCH,
                WorkflowStage.IMPLEMENT,
                WorkflowStage.VERIFY,
                WorkflowStage.INTEGRATE,
            }:
                high_risk_approved = state.high_risk_approved
                state.high_risk_approved = False
                state.high_risk_reason = None

                schedule_outcome = await self._scheduler.run_project_tasks(
                    project_id=project_id,
                    repo_root=repo_path,
                    max_concurrency=max_concurrency,
                    high_risk_approved=high_risk_approved,
                )
                if schedule_outcome.high_risk_gate_id is not None:
                    state.stage = WorkflowStage.GATE_HIGH_RISK
                    state.pending_gate_id = schedule_outcome.high_risk_gate_id
                    state.high_risk_reason = schedule_outcome.high_risk_reason
                    state.resume_stage = WorkflowStage.DISPATCH
                    self._persist_state(state)
                    break

                if schedule_outcome.all_completed:
                    with self._session() as session:
                        gate = self._approval_manager.ensure_pending_gate(
                            session,
                            project_id=project_id,
                            gate_type=GateType.FINAL_DELIVERY,
                        )
                        state.pending_gate_id = gate.id
                    state.stage = WorkflowStage.GATE_DELIVERY
                    self._persist_state(state)
                    break

                state.stage = (
                    WorkflowStage.BLOCKED
                    if schedule_outcome.blocked_task_ids
                    else WorkflowStage.FAILED
                )
                state.pending_gate_id = None
                state.last_error = (
                    f"Task execution incomplete: {len(schedule_outcome.failed_task_ids)} failed, "
                    f"{len(schedule_outcome.blocked_task_ids)} blocked."
                )
                self._persist_state(state)
                break

            break

        return self._to_progress(state)

    def list_approvals(
        self,
        project_id: uuid.UUID,
        *,
        pending_only: bool = True,
    ) -> list[GateSummary]:
        with self._session() as session:
            self._require_project(session, project_id)
            gates = (
                self._gate_repo.list_pending(session, project_id)
                if pending_only
                else self._gate_repo.list_for_project(session, project_id)
            )
            return [self._to_gate_summary(g) for g in gates]

    def resolve_approval(
        self,
        gate_id: uuid.UUID,
        *,
        approved: bool,
        feedback: str | None = None,
    ) -> GateSummary:
        state_to_advance: WorkflowState | None = None
        with self._session() as session:
            resolved = self._approval_manager.resolve_gate(
                session,
                gate_id=gate_id,
                approved=approved,
                feedback=feedback,
            )
            if (
                approved
                and resolved.gate_type == GateType.HIGH_RISK.value
                and resolved.task_id is not None
            ):
                blocked_task = self._task_repo.get(session, resolved.task_id)
                if blocked_task is not None and blocked_task.status == "blocked":
                    transition_task_status(
                        session,
                        blocked_task.id,
                        expected_from="blocked",
                        to_status="pending",
                        clear_claim=True,
                    )

            run = self._run_repo.get_latest_for_project(session, resolved.project_id)
            if run is not None and run.pending_gate_id == gate_id:
                state_to_advance = self._load_workflow_state(session, resolved.project_id)

            summary = GateSummary(
                id=resolved.id,
                project_id=resolved.project_id,
                task_id=resolved.task_id,
                gate_type=resolved.gate_type,
                status=resolved.status,
                feedback=resolved.feedback,
                resolved_at=resolved.resolved_at,
                created_at=resolved.created_at or self._utcnow(),
            )

        if state_to_advance is not None:
            self._workflow.apply_gate_decision(
                state_to_advance,
                approved=approved,
                feedback=feedback,
            )
        return summary

    def list_tasks(self, project_id: uuid.UUID) -> list[TaskSummary]:
        with self._session() as session:
            self._require_project(session, project_id)
            return [
                self._to_task_summary(task)
                for task in self._task_repo.list_for_project(session, project_id)
            ]

    def list_artifacts(
        self,
        project_id: uuid.UUID,
        *,
        artifact_type: str | None = None,
        verify_checksums: bool = False,
    ) -> list[ArtifactSummary]:
        with self._session() as session:
            self._require_project(session, project_id)
            artifacts = self._artifact_service.list_artifacts(
                session,
                project_id,
                artifact_type=artifact_type,
            )
            return [
                ArtifactSummary(
                    id=art.id,
                    project_id=art.project_id,
                    type=art.type,
                    version=art.version,
                    checksum=art.checksum,
                    is_approved=art.is_approved,
                    integrity_valid=(
                        self._artifact_service.verify_integrity(art) if verify_checksums else None
                    ),
                    created_at=art.created_at or self._utcnow(),
                )
                for art in artifacts
            ]

    def get_artifact(
        self,
        project_id: uuid.UUID,
        artifact_id: uuid.UUID,
        *,
        verify_checksum: bool = True,
    ) -> ArtifactDetail:
        with self._session() as session:
            self._require_project(session, project_id)
            artifact = self._artifact_service.get_artifact(session, artifact_id)
            if artifact is None or artifact.project_id != project_id:
                raise DatabaseError(
                    f"Artifact {artifact_id} not found for project {project_id}.",
                    code="ARTIFACT_NOT_FOUND",
                    recoverable=False,
                    context={
                        "project_id": str(project_id),
                        "artifact_id": str(artifact_id),
                    },
                )
            integrity = (
                self._artifact_service.verify_integrity(artifact) if verify_checksum else None
            )
            return ArtifactDetail(
                id=artifact.id,
                project_id=artifact.project_id,
                type=artifact.type,
                version=artifact.version,
                checksum=artifact.checksum,
                is_approved=artifact.is_approved,
                integrity_valid=integrity,
                created_at=artifact.created_at or self._utcnow(),
                content=artifact.content,
            )

    def list_checkpoints(
        self,
        project_id: uuid.UUID,
        *,
        run_id: uuid.UUID | None = None,
        limit: int = 100,
    ) -> list[CheckpointSummary]:
        if not 1 <= limit <= 1000:
            raise ValueError("limit must be between 1 and 1000")
        with self._session() as session:
            self._require_project(session, project_id)
            checkpoints = self._checkpoint_repo.list_for_project(
                session,
                project_id,
                run_id=run_id,
                limit=limit,
            )
            return [
                CheckpointSummary(
                    id=cp.id,
                    run_id=cp.run_id,
                    project_id=cp.project_id,
                    step_index=cp.step_index,
                    stage=cp.stage,
                    checksum=cp.checksum,
                    created_at=cp.created_at or self._utcnow(),
                )
                for cp in checkpoints
            ]

    def list_usage(self, project_id: uuid.UUID, *, limit: int = 500) -> list[TokenUsageSummary]:
        if not 1 <= limit <= 5000:
            raise ValueError("limit must be between 1 and 5000")
        with self._session() as session:
            self._require_project(session, project_id)
            records = self._token_usage_repo.list_recent_for_project(
                session,
                project_id,
                limit=limit,
            )
            return [
                TokenUsageSummary(
                    id=record.id,
                    project_id=record.project_id,
                    task_id=record.task_id,
                    agent_role=record.agent_role,
                    provider=record.provider,
                    model=record.model,
                    prompt_tokens=record.prompt_tokens,
                    completion_tokens=record.completion_tokens,
                    total_tokens=record.prompt_tokens + record.completion_tokens,
                    cost_usd=record.cost_usd,
                    status=record.status,
                    created_at=record.created_at or self._utcnow(),
                )
                for record in records
            ]

    def list_logs(
        self,
        project_id: uuid.UUID,
        *,
        security: bool = False,
        limit: int = 50,
    ) -> list[LogEntrySummary]:
        with self._session() as session:
            self._require_project(session, project_id)
            if security:
                sec_logs = self._security_log_repo.list_for_project(
                    session, project_id, limit=limit
                )
                return [
                    LogEntrySummary(
                        id=entry.id,
                        project_id=entry.project_id,
                        task_id=entry.task_id,
                        category="security",
                        actor=entry.actor,
                        action_or_event=entry.event_type,
                        status_or_decision=entry.decision,
                        severity=entry.severity,
                        details=dict(entry.details or {}),
                        created_at=entry.created_at or self._utcnow(),
                    )
                    for entry in sec_logs
                ]

            exec_logs = self._log_repo.list_for_project(session, project_id, limit=limit)
            return [
                LogEntrySummary(
                    id=entry.id,
                    project_id=entry.project_id,
                    task_id=entry.task_id,
                    category="execution",
                    actor=entry.agent_role,
                    action_or_event=entry.action,
                    status_or_decision=entry.status,
                    severity=None,
                    details=dict(entry.details or {}),
                    created_at=entry.created_at or self._utcnow(),
                )
                for entry in exec_logs
            ]

    def recover_project(self, project_id: uuid.UUID) -> RecoveryPlan:
        with self._session() as session:
            project = self._require_project(session, project_id)
            return self._recovery_manager.recover_project(
                session,
                project_id=project_id,
                repo_root=Path(project.repo_path),
            )

    async def deliver_project(self, project_id: uuid.UUID) -> DeliveryOutcome:
        with self._session() as session:
            project = self._require_project(session, project_id)
            repo_path = Path(project.repo_path)
            project_name = project.name
            run = self._run_repo.get_latest_for_project(session, project_id)
            run_id = run.id if run is not None else None
            raw_idea = run.raw_idea if run is not None else ""

            delivery_gates = [
                g
                for g in self._gate_repo.list_for_project(session, project_id)
                if g.gate_type == GateType.FINAL_DELIVERY.value
            ]
            approved_gates = [g for g in delivery_gates if g.status == "approved"]
            if not approved_gates:
                if delivery_gates:
                    self._approval_manager.require_approved_gate(
                        session,
                        delivery_gates[-1].id,
                        expected_gate_type=GateType.FINAL_DELIVERY,
                    )
                raise ApprovalError(
                    "Final delivery gate has not been created or approved.",
                    code="GATE_NOT_APPROVED",
                    context={"project_id": str(project_id)},
                )
            approved_gate = approved_gates[-1]
            approved_at = approved_gate.resolved_at or self._utcnow()

            integ_res = self._integrator.deliver_to_main(
                repo_path,
                delivery_approved=True,
                session=session,
                gate_id=approved_gate.id,
                project_id=project_id,
            )
            if not integ_res.merged:
                return DeliveryOutcome(
                    project_id=project_id,
                    delivered=False,
                    summary=integ_res.message,
                    integration_result=integ_res,
                )

            self._integrator.cleanup_merged_worktrees(repo_path)

            tasks = self._task_repo.list_for_project(session, project_id)
            total_tasks = len(tasks)
            completed_tasks = sum(1 for t in tasks if t.status == "completed")
            task_results = [
                {"task_id": str(t.id), "title": t.title, "status": t.status} for t in tasks
            ]
            artifacts = self._artifact_repo.list_for_project(session, project_id)
            artifact_refs = [
                ArtifactReference(
                    artifact_id=a.id,
                    artifact_type=ArtifactType(a.type),
                    version=a.version,
                    checksum=a.checksum,
                )
                for a in artifacts
                if a.type in {t.value for t in ArtifactType}
            ]
            verification_refs = [
                ref
                for ref in artifact_refs
                if ref.artifact_type == ArtifactType.VERIFICATION_EVIDENCE
            ]
            total_tokens, cost_usd = self._token_usage_repo.sum_tokens_and_cost(session, project_id)
            state_snapshot = (
                self._load_workflow_state(session, project_id)
                if run is not None
                else WorkflowState(project_id=project_id, raw_idea=raw_idea)
            )

        delivery_input = DeliveryReportInput(
            context=AgentContext(
                project_id=project_id,
                artifact_refs=artifact_refs,
                provenance="factory:deliver_project",
            ),
            instructions="Generate the final project delivery report.",
            project_name=project_name,
            raw_idea=raw_idea,
            artifacts=artifact_refs,
            task_results=task_results,
            total_tasks=total_tasks,
            completed_tasks=completed_tasks,
            verification_evidence=verification_refs,
            verification_decision=(
                VerificationDecision.PASS if completed_tasks == total_tasks else None
            ),
            total_tokens=total_tokens,
            estimated_cost_usd=cost_usd,
        )
        report_out = await self._delivery_coordinator.run(delivery_input)

        report_payload: dict[str, Any] = {
            "project_id": str(project_id),
            "project_name": project_name,
            "run_id": str(run_id) if run_id is not None else None,
            "summary": report_out.summary,
            "highlights": list(report_out.highlights),
            "recommendations": list(report_out.recommendations),
            "release_ready": report_out.release_ready,
            "total_tasks": total_tasks,
            "completed_tasks": completed_tasks,
            "total_tokens": total_tokens,
            "estimated_cost_usd": str(cost_usd),
            "commit_sha": integ_res.commit_sha,
            "artifact_ids": [str(ref.artifact_id) for ref in artifact_refs],
        }
        checksum = self._compute_report_checksum(report_payload)

        with self._session() as session:
            delivery_artifact = self._artifact_service.create_artifact(
                session,
                project_id=project_id,
                artifact_type=ArtifactType.DELIVERY_REPORT,
                content=json.dumps(report_payload, indent=2, sort_keys=True),
                is_approved=True,
            )
            delivery_record = self._delivery_repo.create(
                session,
                project_id=project_id,
                run_id=run_id,
                artifact_id=delivery_artifact.id,
                summary=report_out.summary,
                total_tasks=total_tasks,
                completed_tasks=completed_tasks,
                total_tokens=total_tokens,
                estimated_cost_usd=cost_usd,
                report_payload=report_payload,
                checksum=checksum,
                approved_at=approved_at,
            )
            state_snapshot.stage = WorkflowStage.DELIVERED
            state_snapshot.pending_gate_id = None
            state_snapshot.delivery_report_id = delivery_record.id
            state_snapshot.artifact_ids[ArtifactType.DELIVERY_REPORT.value] = delivery_artifact.id

            if run_id is not None:
                self._run_repo.update_state(
                    session,
                    run_id,
                    current_stage=WorkflowStage.DELIVERED.value,
                    status="completed",
                    clear_pending_gate=True,
                    completed_at=self._utcnow(),
                )
                step_idx = self._checkpoint_repo.get_next_step_index(session, run_id)
                cp_payload = state_snapshot.to_checkpoint_payload()
                self._checkpoint_repo.create(
                    session,
                    run_id=run_id,
                    project_id=project_id,
                    step_index=step_idx,
                    stage=WorkflowStage.DELIVERED.value,
                    state_payload=cp_payload,
                    checksum=compute_checkpoint_checksum(cp_payload),
                )
            self._project_repo.update_stage(session, project_id, WorkflowStage.DELIVERED.value)
            self._log_repo.append(
                session,
                project_id=project_id,
                agent_role="delivery_coordinator",
                action="project_delivered",
                status="completed",
                details={
                    "delivery_report_id": str(delivery_record.id),
                    "artifact_id": str(delivery_artifact.id),
                    "commit_sha": integ_res.commit_sha,
                },
            )

        return DeliveryOutcome(
            project_id=project_id,
            delivered=True,
            delivery_report_id=delivery_record.id,
            artifact_id=delivery_artifact.id,
            summary=report_out.summary,
            total_tasks=total_tasks,
            completed_tasks=completed_tasks,
            total_tokens=total_tokens,
            estimated_cost_usd=cost_usd,
            integration_result=integ_res,
        )
