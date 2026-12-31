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
from frontman.core.errors import WorkflowError
from frontman.db.models import Task
from frontman.db.repositories import (
    ApprovalGateRepository,
    ExecutionLogRepository,
    TaskRepository,
)
from frontman.db.session import session_scope
from frontman.orchestrator.approvals import ApprovalManager, GateType
from frontman.orchestrator.artifacts import ArtifactService
from frontman.orchestrator.claiming import (
    claim_next_tasks,
    complete_task,
    fail_task,
    propagate_blocked_dependents,
    transition_task_status,
)
from frontman.orchestrator.integrator import IntegrationCoordinator
from frontman.security.audit import AuditSeverity, SecurityAuditService
from frontman.workspace.runner import ApprovalRequiredError
from frontman.workspace.worktree import GitWorktreeManager, WorktreeError, WorktreeInfo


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
        self._gate_repo = ApprovalGateRepository()
        self._worktree_lock = asyncio.Lock()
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
        async with self._worktree_lock:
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
        *,
        repo_root: Path,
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
                repo_root,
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

        approval_errors = [
            err.message for err in verify_out.errors if "requires approval" in err.message.lower()
        ]
        if (
            verify_out.status == AgentStatus.BLOCKED
            or verify_out.decision == VerificationDecision.BLOCKED
            or approval_errors
        ):
            reason = (
                "; ".join(approval_errors)
                or "; ".join(err.message for err in verify_out.errors)
                or "Verification requires approval."
            )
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

    async def _integrate_verified_task(
        self,
        task: _TaskSnapshot,
        *,
        repo_root: Path,
        base_branch: str,
        integration_branch: str,
        changed_files: list[str],
        high_risk_approved: bool,
    ) -> _TaskStepResult:
        with session_scope(self._session_factory) as session:
            transition_task_status(
                session,
                task.id,
                expected_from="verified",
                to_status="integrating",
            )

        integ_res = await self._integrator.integrate_task_branch_async(
            repo_root,
            str(task.id),
            base_branch=base_branch,
            integration_branch=integration_branch,
            changed_files=changed_files,
            project_id=task.project_id,
        )

        if integ_res.merged:
            with session_scope(self._session_factory) as session:
                complete_task(session, task.id)
                self._log_repo.append(
                    session,
                    project_id=task.project_id,
                    task_id=task.id,
                    agent_role="integrator",
                    action="task_integrated",
                    status="completed",
                    details={
                        "message": integ_res.message,
                        "commit_sha": integ_res.commit_sha,
                    },
                )
            return _TaskStepResult(task_id=task.id, final_status="completed")

        if integ_res.conflict:
            with session_scope(self._session_factory) as session:
                transition_task_status(
                    session,
                    task.id,
                    expected_from="integrating",
                    to_status="blocked",
                    clear_claim=True,
                )
                self._log_repo.append(
                    session,
                    project_id=task.project_id,
                    task_id=task.id,
                    agent_role="integrator",
                    action="task_integration_conflict",
                    status="blocked",
                    details={"message": integ_res.message},
                )
            return _TaskStepResult(task_id=task.id, final_status="blocked")

        if integ_res.high_risk_detected and not high_risk_approved:
            gate_id = self._escalate_high_risk(task, reason=integ_res.message)
            return _TaskStepResult(
                task_id=task.id,
                final_status="blocked",
                high_risk_gate_id=gate_id,
                high_risk_reason=integ_res.message,
            )

        with session_scope(self._session_factory) as session:
            failed = fail_task(
                session,
                task.id,
                integ_res.message,
                max_retries=self._max_retries,
                log_repo=self._log_repo,
            )
            return _TaskStepResult(task_id=task.id, final_status=failed.status)

    async def _execute_single_task(
        self,
        task: _TaskSnapshot,
        *,
        semaphore: asyncio.Semaphore,
        repo_root: Path,
        base_branch: str,
        integration_branch: str,
        high_risk_approved: bool,
    ) -> _TaskStepResult:
        async with semaphore:
            try:
                if task.status == "verified":
                    try:
                        wt_info = await asyncio.to_thread(
                            self._worktree_mgr.inspect_worktree,
                            repo_root,
                            str(task.id),
                        )
                    except WorktreeError as exc:
                        with session_scope(self._session_factory) as session:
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
                                action="task_worktree_missing",
                                status="blocked",
                                details={"error": str(exc)},
                            )
                        return _TaskStepResult(task_id=task.id, final_status="blocked")
                    changed = await asyncio.to_thread(
                        self._discover_changed_files,
                        wt_info.path,
                        integration_branch,
                    )
                    return await self._integrate_verified_task(
                        task,
                        repo_root=repo_root,
                        base_branch=base_branch,
                        integration_branch=integration_branch,
                        changed_files=changed,
                        high_risk_approved=high_risk_approved,
                    )

                context = self._build_task_context(task)
                changed_files: list[str] = []

                if task.status == "verifying":
                    wt_info = await asyncio.to_thread(
                        self._worktree_mgr.inspect_worktree,
                        repo_root,
                        str(task.id),
                    )
                    changed_files = await asyncio.to_thread(
                        self._discover_changed_files,
                        wt_info.path,
                        integration_branch,
                    )
                else:
                    wt_info = await self._prepare_task_worktree(
                        task,
                        repo_root=repo_root,
                        integration_branch=integration_branch,
                    )
                    impl_out = await self._run_implementer(
                        task, wt_info, context, repo_root=repo_root
                    )
                    changed_files = list(impl_out.changed_files)

                    if impl_out.status == AgentStatus.BLOCKED:
                        reason = (
                            "; ".join(impl_out.blockers)
                            or "; ".join(e.message for e in impl_out.errors)
                            or "Implementer blocked."
                        )
                        with session_scope(self._session_factory) as session:
                            transition_task_status(
                                session,
                                task.id,
                                expected_from="in_progress",
                                to_status="blocked",
                                clear_claim=True,
                            )
                            self._log_repo.append(
                                session,
                                project_id=task.project_id,
                                task_id=task.id,
                                agent_role="implementer",
                                action="task_blocked",
                                status="blocked",
                                details={"reason": reason},
                            )
                        return _TaskStepResult(task_id=task.id, final_status="blocked")

                    if impl_out.status != AgentStatus.SUCCEEDED:
                        reason = (
                            "; ".join(e.message for e in impl_out.errors)
                            or impl_out.summary
                            or "Implementer execution failed."
                        )
                        with session_scope(self._session_factory) as session:
                            failed = fail_task(
                                session,
                                task.id,
                                reason,
                                max_retries=self._max_retries,
                                log_repo=self._log_repo,
                            )
                            return _TaskStepResult(
                                task_id=task.id,
                                final_status=failed.status,
                            )

                    with session_scope(self._session_factory) as session:
                        transition_task_status(
                            session,
                            task.id,
                            expected_from="in_progress",
                            to_status="verifying",
                        )

                verify_out, escalated_verify = await self._run_independent_verification(
                    task,
                    wt_info,
                    context,
                    changed_files=changed_files,
                    high_risk_approved=high_risk_approved,
                )
                if escalated_verify is not None:
                    return escalated_verify

                sec_escalated = await self._run_security_review(
                    task,
                    wt_info,
                    context,
                    changed_files=changed_files,
                    integration_branch=integration_branch,
                    high_risk_approved=high_risk_approved,
                )
                if sec_escalated is not None:
                    return sec_escalated

                if verify_out is None or verify_out.decision != VerificationDecision.PASS:
                    decision_label = verify_out.decision.value if verify_out is not None else "NONE"
                    failed_list = (
                        ", ".join(verify_out.failed_checks)
                        if verify_out is not None and verify_out.failed_checks
                        else "no passing checks"
                    )
                    reason = f"Independent verification {decision_label}: {failed_list}"
                    with session_scope(self._session_factory) as session:
                        failed = fail_task(
                            session,
                            task.id,
                            reason,
                            max_retries=self._max_retries,
                            log_repo=self._log_repo,
                        )
                        return _TaskStepResult(task_id=task.id, final_status=failed.status)

                with session_scope(self._session_factory) as session:
                    transition_task_status(
                        session,
                        task.id,
                        expected_from="verifying",
                        to_status="verified",
                    )

                return await self._integrate_verified_task(
                    task,
                    repo_root=repo_root,
                    base_branch=base_branch,
                    integration_branch=integration_branch,
                    changed_files=changed_files,
                    high_risk_approved=high_risk_approved,
                )
            except Exception as exc:
                with session_scope(self._session_factory) as session:
                    failed = fail_task(
                        session,
                        task.id,
                        f"Unhandled task execution error: {exc}",
                        max_retries=self._max_retries,
                        log_repo=self._log_repo,
                    )
                    return _TaskStepResult(task_id=task.id, final_status=failed.status)

    @staticmethod
    def _to_snapshot(task: Task) -> _TaskSnapshot:
        return _TaskSnapshot(
            id=task.id,
            project_id=task.project_id,
            title=task.title,
            description=task.description,
            acceptance_criteria=task.acceptance_criteria,
            status=task.status,
            retry_count=task.retry_count,
        )

    async def run_project_tasks(
        self,
        *,
        project_id: uuid.UUID,
        repo_root: Path,
        base_branch: str = "main",
        integration_branch: str = "frontman/integration",
        max_concurrency: int | None = None,
        high_risk_approved: bool = False,
    ) -> TaskScheduleOutcome:
        effective_concurrency = (
            max(1, max_concurrency) if max_concurrency is not None else self._max_concurrency
        )
        semaphore = asyncio.Semaphore(effective_concurrency)

        await asyncio.to_thread(
            self._worktree_mgr.ensure_integration_branch,
            repo_root,
            base_branch,
            integration_branch,
        )

        high_risk_gate_id: uuid.UUID | None = None
        high_risk_reason: str | None = None
        one_shot_high_risk_approved = high_risk_approved

        while True:
            wave_tasks: list[_TaskSnapshot] = []
            with session_scope(self._session_factory) as session:
                if one_shot_high_risk_approved:
                    approved_task_ids = {
                        gate.task_id
                        for gate in self._gate_repo.list_for_project(session, project_id)
                        if gate.gate_type == GateType.HIGH_RISK.value
                        and gate.status == "approved"
                        and gate.task_id is not None
                    }
                    if approved_task_ids:
                        for task in self._task_repo.list_for_project(session, project_id):
                            if task.status == "blocked" and task.id in approved_task_ids:
                                transition_task_status(
                                    session,
                                    task.id,
                                    expected_from="blocked",
                                    to_status="pending",
                                    clear_claim=True,
                                )
                                self._log_repo.append(
                                    session,
                                    project_id=project_id,
                                    task_id=task.id,
                                    agent_role="scheduler",
                                    action="high_risk_task_resumed",
                                    status="pending",
                                    details={"high_risk_approved": True},
                                )

                propagate_blocked_dependents(
                    session,
                    project_id,
                    log_repo=self._log_repo,
                )

                existing_tasks = self._task_repo.list_for_project(session, project_id)
                resumable = [
                    self._to_snapshot(t)
                    for t in existing_tasks
                    if t.status in {"verified", "verifying"}
                ]
                wave_tasks.extend(resumable[:effective_concurrency])

                remaining_slots = max(0, effective_concurrency - len(wave_tasks))
                if remaining_slots > 0:
                    claimed = claim_next_tasks(
                        session,
                        project_id=project_id,
                        worker_id=f"scheduler-{uuid.uuid4().hex[:8]}",
                        limit=remaining_slots,
                    )
                    wave_tasks.extend(self._to_snapshot(t) for t in claimed)

                if not wave_tasks:
                    refreshed = self._task_repo.list_for_project(session, project_id)
                    pending_tasks = [t for t in refreshed if t.status == "pending"]
                    if pending_tasks:
                        deadlocked_ids = [str(t.id) for t in pending_tasks]
                        for pending_task in pending_tasks:
                            pending_task.status = "blocked"
                            pending_task.claimed_by = None
                            pending_task.claimed_at = None
                        self._log_repo.append(
                            session,
                            project_id=project_id,
                            agent_role="scheduler",
                            action="dependency_deadlock_detected",
                            status="blocked",
                            details={"deadlocked_task_ids": deadlocked_ids},
                        )
                        session.flush()
                        raise WorkflowError(
                            "Dependency deadlock detected: pending tasks remain with zero "
                            "claimable or active tasks.",
                            code="DEPENDENCY_DEADLOCK",
                            context={
                                "project_id": str(project_id),
                                "deadlocked_task_ids": deadlocked_ids,
                            },
                        )
                    break

            results = await asyncio.gather(
                *(
                    self._execute_single_task(
                        task,
                        semaphore=semaphore,
                        repo_root=repo_root,
                        base_branch=base_branch,
                        integration_branch=integration_branch,
                        high_risk_approved=one_shot_high_risk_approved,
                    )
                    for task in wave_tasks
                )
            )
            one_shot_high_risk_approved = False

            for res in results:
                if res.high_risk_gate_id is not None:
                    high_risk_gate_id = res.high_risk_gate_id
                    high_risk_reason = res.high_risk_reason
                    break
            if high_risk_gate_id is not None:
                break

        with session_scope(self._session_factory) as session:
            final_tasks = self._task_repo.list_for_project(session, project_id)
            completed_ids = [t.id for t in final_tasks if t.status == "completed"]
            failed_ids = [t.id for t in final_tasks if t.status == "failed"]
            blocked_ids = [t.id for t in final_tasks if t.status == "blocked"]
            all_completed = bool(final_tasks) and len(completed_ids) == len(final_tasks)
            if not final_tasks:
                all_completed = True

        return TaskScheduleOutcome(
            project_id=project_id,
            completed_task_ids=completed_ids,
            failed_task_ids=failed_ids,
            blocked_task_ids=blocked_ids,
            high_risk_gate_id=high_risk_gate_id,
            high_risk_reason=high_risk_reason,
            deadlock_detected=False,
            all_completed=all_completed,
        )
