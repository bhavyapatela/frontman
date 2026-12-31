import asyncio
import json
import subprocess
import uuid
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel, Field
from sqlalchemy.orm import Session, sessionmaker

from frontman.agents.context import ContextManager
from frontman.agents.contracts import (
    AcceptanceCriterion,
    AgentContext,
    AgentStatus,
    ArtifactReference,
    ArtifactType,
    ImplementerInput,
    ImplementerOutput,
    SecurityReviewInput,
    VerificationDecision,
    VerifierInput,
    VerifierOutput,
)
from frontman.agents.implementer import ImplementerAgent
from frontman.agents.security_reviewer import SecurityReviewerAgent
from frontman.agents.verifier import VerifierAgent
from frontman.db.repositories import ExecutionLogRepository, TaskRepository
from frontman.db.session import session_scope
from frontman.orchestrator.approvals import ApprovalManager, GateType
from frontman.orchestrator.artifacts import ArtifactService
from frontman.orchestrator.claiming import fail_task, transition_task_status
from frontman.orchestrator.integrator import IntegrationCoordinator
from frontman.security.audit import AuditSeverity, SecurityAuditService
from frontman.workspace.runner import ApprovalRequiredError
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

    def _build_task_context(self, task: _TaskSnapshot) -> AgentContext:
        with session_scope(self._session_factory) as session:
            refs = self._collect_artifact_refs(session, task.project_id)
        return AgentContext(
            project_id=task.project_id,
            task_id=task.id,
            artifact_refs=refs,
            provenance=f"scheduler:{task.id}",
        )

    async def _run_implementer(
        self,
        task: _TaskSnapshot,
        wt_info: WorktreeInfo,
        context: AgentContext,
    ) -> ImplementerOutput:
        criteria = [AcceptanceCriterion(id="ac-1", description=task.acceptance_criteria)]
        impl_out = await self._implementer.run(
            ImplementerInput(
                context=context,
                instructions=f"{task.title}\n\n{task.description}",
                task_id=task.id,
                worktree_path=str(wt_info.path),
                acceptance_criteria=criteria,
            )
        )
        if impl_out.status == AgentStatus.SUCCEEDED and impl_out.commit_sha is None:
            inspected = await asyncio.to_thread(
                self._worktree_mgr.inspect_worktree,
                wt_info.path.parent.parent,
                str(task.id),
            )
            if inspected.is_dirty:
                await asyncio.to_thread(
                    self._worktree_mgr.commit_changes,
                    wt_info.path,
                    f"feat(task-{task.id}): {task.title[:60]}",
                )
        return impl_out

    def _escalate_high_risk(
        self,
        task: _TaskSnapshot,
        *,
        reason: str,
    ) -> uuid.UUID:
        with session_scope(self._session_factory) as session:
            gate = self._approval_manager.ensure_pending_gate(
                session,
                project_id=task.project_id,
                gate_type=GateType.HIGH_RISK,
                task_id=task.id,
            )
            transition_task_status(
                session,
                task.id,
                to_status="blocked",
                clear_claim=True,
            )
            self._log_repo.append(
                session,
                project_id=task.project_id,
                task_id=task.id,
                agent_role="scheduler",
                action="high_risk_escalated",
                status="blocked",
                details={"gate_id": str(gate.id), "reason": reason},
            )
            if self._audit_service is not None:
                self._audit_service.record_event(
                    event_type="high_risk_finding",
                    decision="require_approval",
                    reason=reason,
                    actor="scheduler",
                    severity=AuditSeverity.HIGH,
                    project_id=task.project_id,
                    task_id=task.id,
                    details={"gate_id": str(gate.id)},
                    session=session,
                )
            return gate.id

    async def _run_independent_verification(
        self,
        task: _TaskSnapshot,
        wt_info: WorktreeInfo,
        context: AgentContext,
        *,
        changed_files: list[str],
        high_risk_approved: bool,
    ) -> tuple[VerifierOutput | None, _TaskStepResult | None]:
        criteria = [AcceptanceCriterion(id="ac-1", description=task.acceptance_criteria)]
        try:
            verify_out = await self._verifier.run(
                VerifierInput(
                    context=context,
                    instructions=f"Independently verify task '{task.title}'.",
                    task_id=task.id,
                    worktree_path=str(wt_info.path),
                    acceptance_criteria=criteria,
                    changed_files=changed_files,
                )
            )
        except ApprovalRequiredError as exc:
            reason = f"Verification command requires approval: {exc}"
            if not high_risk_approved:
                gate_id = self._escalate_high_risk(task, reason=reason)
                return None, _TaskStepResult(
                    task_id=task.id,
                    final_status="blocked",
                    high_risk_gate_id=gate_id,
                    high_risk_reason=reason,
                )
            with session_scope(self._session_factory) as session:
                failed = fail_task(
                    session,
                    task.id,
                    reason,
                    max_retries=self._max_retries,
                    log_repo=self._log_repo,
                )
                return None, _TaskStepResult(task_id=task.id, final_status=failed.status)

        if self._artifact_service is not None:
            with session_scope(self._session_factory) as session:
                self._artifact_service.create_artifact(
                    session,
                    project_id=task.project_id,
                    artifact_type=ArtifactType.VERIFICATION_EVIDENCE,
                    content=json.dumps(
                        {
                            "task_id": str(task.id),
                            "decision": verify_out.decision.value,
                            "failed_checks": verify_out.failed_checks,
                            "findings": [f.model_dump(mode="json") for f in verify_out.findings],
                            "evidence_refs": [
                                r.model_dump(mode="json") for r in verify_out.evidence_refs
                            ],
                        },
                        indent=2,
                        sort_keys=True,
                    ),
                    is_approved=verify_out.decision == VerificationDecision.PASS,
                )
        return verify_out, None

    @staticmethod
    def _discover_changed_files(worktree_path: Path, base_branch: str) -> list[str]:
        proc = subprocess.run(
            ["git", "diff", "--name-only", f"{base_branch}..HEAD"],
            cwd=str(worktree_path),
            capture_output=True,
            text=True,
            shell=False,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return [line.strip() for line in proc.stdout.splitlines() if line.strip()]
        status_proc = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=str(worktree_path),
            capture_output=True,
            text=True,
            shell=False,
            check=False,
        )
        if status_proc.returncode == 0 and status_proc.stdout.strip():
            files: list[str] = []
            for line in status_proc.stdout.splitlines():
                if len(line) > 3:
                    files.append(line[3:].strip())
            return files
        return []

    async def _run_security_review(
        self,
        task: _TaskSnapshot,
        wt_info: WorktreeInfo,
        context: AgentContext,
        *,
        changed_files: list[str],
        integration_branch: str,
        high_risk_approved: bool,
    ) -> _TaskStepResult | None:
        files_to_scan = list(changed_files)
        if not files_to_scan:
            files_to_scan = await asyncio.to_thread(
                self._discover_changed_files,
                wt_info.path,
                integration_branch,
            )

        sec_out = await self._security_reviewer.run(
            SecurityReviewInput(
                context=context,
                instructions=f"Security review for task '{task.title}': {task.description}",
                worktree_path=str(wt_info.path),
                changed_files=files_to_scan,
            )
        )
        high_or_critical = [
            f for f in sec_out.findings if f.severity.lower() in {"critical", "high"}
        ]
        if sec_out.decision != VerificationDecision.PASS or high_or_critical:
            reason = (
                "; ".join(f.message for f in (high_or_critical or sec_out.findings))
                or "Security reviewer reported blocking findings."
            )
            if not high_risk_approved:
                gate_id = self._escalate_high_risk(task, reason=reason)
                return _TaskStepResult(
                    task_id=task.id,
                    final_status="blocked",
                    high_risk_gate_id=gate_id,
                    high_risk_reason=reason,
                )
        return None
