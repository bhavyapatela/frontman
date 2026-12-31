import hmac
import subprocess
import uuid
from collections.abc import Mapping
from pathlib import Path

from pydantic import BaseModel, Field
from pydantic import ValidationError as PydanticValidationError
from sqlalchemy.orm import Session

from frontman.core.errors import RecoveryError
from frontman.db.repositories import (
    ExecutionLogRepository,
    ProjectRepository,
    TaskRepository,
    WorkflowCheckpointRepository,
    WorkflowRunRepository,
)
from frontman.orchestrator.state import (
    WorkflowStage,
    WorkflowState,
    compute_checkpoint_checksum,
)
from frontman.workspace.worktree import GitWorktreeManager, WorktreeError


class RecoveryAction(BaseModel):
    task_id: str
    previous_status: str
    new_status: str
    worktree_preserved: bool
    reason: str


class RecoveryPlan(BaseModel):
    project_id: uuid.UUID
    run_id: uuid.UUID | None = None
    checkpoint_verified: bool = True
    checkpoint_stage: str | None = None
    resume_stage: WorkflowStage
    actions: list[RecoveryAction] = Field(default_factory=list)
    blocked_task_ids: list[str] = Field(default_factory=list)
    reset_task_ids: list[str] = Field(default_factory=list)
    summary: str = ""


class RecoveryManager:
    def __init__(
        self,
        worktree_mgr: GitWorktreeManager | None = None,
        *,
        project_repo: ProjectRepository | None = None,
        task_repo: TaskRepository | None = None,
        run_repo: WorkflowRunRepository | None = None,
        checkpoint_repo: WorkflowCheckpointRepository | None = None,
        log_repo: ExecutionLogRepository | None = None,
    ) -> None:
        self._worktree_mgr = worktree_mgr or GitWorktreeManager()
        self._project_repo = project_repo or ProjectRepository()
        self._task_repo = task_repo or TaskRepository()
        self._run_repo = run_repo or WorkflowRunRepository()
        self._checkpoint_repo = checkpoint_repo or WorkflowCheckpointRepository()
        self._log_repo = log_repo or ExecutionLogRepository()

    def _run_git(self, cwd: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", *args],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            shell=False,
            check=False,
        )

    def _cleanup_integration_worktree(self, repo_root: Path) -> bool:
        integ_wt = (repo_root / ".worktrees" / "_integration").resolve()
        if not integ_wt.is_dir() or not (integ_wt / ".git").exists():
            return False

        cleaned = False
        merge_head = self._run_git(integ_wt, ["rev-parse", "-q", "--verify", "MERGE_HEAD"])
        if merge_head.returncode == 0:
            self._run_git(integ_wt, ["merge", "--abort"])
            cleaned = True

        status_proc = self._run_git(integ_wt, ["status", "--porcelain"])
        if status_proc.returncode == 0 and status_proc.stdout.strip():
            self._run_git(integ_wt, ["reset", "--hard", "HEAD"])
            cleaned = True

        return cleaned

    def evaluate_stale_task(
        self,
        *,
        repo_root: Path,
        task_id: str,
        status: str,
    ) -> RecoveryAction:
        if status == "blocked":
            return RecoveryAction(
                task_id=task_id,
                previous_status=status,
                new_status="blocked",
                worktree_preserved=True,
                reason="Blocked tasks require human resolution and are never auto-reset.",
            )

        if status == "claimed":
            return RecoveryAction(
                task_id=task_id,
                previous_status=status,
                new_status="pending",
                worktree_preserved=True,
                reason="Claimed task had not started; safely reset to pending.",
            )

        if status == "verifying":
            return RecoveryAction(
                task_id=task_id,
                previous_status=status,
                new_status="verifying",
                worktree_preserved=True,
                reason="Verifying task preserved for idempotent re-verification.",
            )

        if status == "verified":
            return RecoveryAction(
                task_id=task_id,
                previous_status=status,
                new_status="verified",
                worktree_preserved=True,
                reason="Verified task preserved for idempotent re-integration.",
            )

        if status == "integrating":
            aborted = self._cleanup_integration_worktree(repo_root)
            try:
                self._worktree_mgr.inspect_worktree(repo_root, task_id)
            except WorktreeError:
                return RecoveryAction(
                    task_id=task_id,
                    previous_status=status,
                    new_status="blocked",
                    worktree_preserved=False,
                    reason="Task worktree missing during integration recovery; marked blocked.",
                )
            reason = (
                "Aborted incomplete integration merge and reset task to verified "
                "for idempotent re-integration."
                if aborted
                else "Reset integrating task to verified for idempotent re-integration."
            )
            return RecoveryAction(
                task_id=task_id,
                previous_status=status,
                new_status="verified",
                worktree_preserved=True,
                reason=reason,
            )

        if status == "in_progress":
            try:
                info = self._worktree_mgr.inspect_worktree(repo_root, task_id)
                if info.is_dirty:
                    return RecoveryAction(
                        task_id=task_id,
                        previous_status=status,
                        new_status="blocked",
                        worktree_preserved=True,
                        reason="In-progress task has uncommitted changes; preserved as blocked.",
                    )
            except WorktreeError:
                pass
            return RecoveryAction(
                task_id=task_id,
                previous_status=status,
                new_status="pending",
                worktree_preserved=True,
                reason="Clean in-progress task reset to pending.",
            )

        return RecoveryAction(
            task_id=task_id,
            previous_status=status,
            new_status=status,
            worktree_preserved=True,
            reason="No recovery action needed.",
        )

    def _mark_corrupted_checkpoint(
        self,
        session: Session,
        *,
        project_id: uuid.UUID,
        run_id: uuid.UUID | None,
        checkpoint_id: uuid.UUID,
        error: str,
    ) -> None:
        self._log_repo.append(
            session,
            project_id=project_id,
            agent_role="recovery_manager",
            action="checkpoint_payload_corrupted",
            status="blocked",
            details={"checkpoint_id": str(checkpoint_id), "error": error},
        )
        if run_id is not None:
            self._run_repo.update_state(
                session,
                run_id,
                current_stage=WorkflowStage.BLOCKED.value,
                status="blocked",
                last_error=f"Corrupted workflow checkpoint payload: {error}",
            )
        self._project_repo.update_stage(session, project_id, WorkflowStage.BLOCKED.value)
        session.flush()

    def recover_project(
        self,
        session: Session,
        *,
        project_id: uuid.UUID,
        repo_root: Path,
    ) -> RecoveryPlan:
        project = self._project_repo.get(session, project_id)
        if project is None:
            raise RecoveryError(
                f"Project {project_id} not found for recovery.",
                code="PROJECT_NOT_FOUND",
                context={"project_id": str(project_id)},
            )

        run = self._run_repo.get_latest_for_project(session, project_id)
        checkpoint = (
            self._checkpoint_repo.get_latest_for_run(session, run.id) if run is not None else None
        ) or self._checkpoint_repo.get_latest_for_project(session, project_id)

        restored_state: WorkflowState | None = None
        checkpoint_stage: str | None = None
        if checkpoint is not None:
            if not isinstance(checkpoint.state_payload, Mapping):
                self._mark_corrupted_checkpoint(
                    session,
                    project_id=project_id,
                    run_id=run.id if run is not None else None,
                    checkpoint_id=checkpoint.id,
                    error="Checkpoint state_payload is not a mapping.",
                )
                raise RecoveryError(
                    "Corrupted workflow checkpoint payload: expected mapping.",
                    code="CHECKPOINT_CORRUPTED",
                    context={"project_id": str(project_id), "checkpoint_id": str(checkpoint.id)},
                )

            expected_checksum = compute_checkpoint_checksum(checkpoint.state_payload)
            if not checkpoint.checksum or not hmac.compare_digest(
                checkpoint.checksum, expected_checksum
            ):
                self._log_repo.append(
                    session,
                    project_id=project_id,
                    agent_role="recovery_manager",
                    action="checkpoint_integrity_failed",
                    status="blocked",
                    details={
                        "checkpoint_id": str(checkpoint.id),
                        "expected_checksum": expected_checksum,
                        "actual_checksum": checkpoint.checksum,
                    },
                )
                if run is not None:
                    self._run_repo.update_state(
                        session,
                        run.id,
                        current_stage=WorkflowStage.BLOCKED.value,
                        status="blocked",
                        last_error=(
                            "Workflow checkpoint checksum mismatch; "
                            "possible tampering or corruption."
                        ),
                    )
                self._project_repo.update_stage(session, project_id, WorkflowStage.BLOCKED.value)
                session.flush()
                raise RecoveryError(
                    "Workflow checkpoint checksum verification failed; recovery aborted.",
                    code="CHECKPOINT_CHECKSUM_MISMATCH",
                    context={
                        "project_id": str(project_id),
                        "checkpoint_id": str(checkpoint.id),
                    },
                )

            if not checkpoint.state_payload:
                self._mark_corrupted_checkpoint(
                    session,
                    project_id=project_id,
                    run_id=run.id if run is not None else None,
                    checkpoint_id=checkpoint.id,
                    error="Checkpoint state_payload is empty.",
                )
                raise RecoveryError(
                    "Corrupted workflow checkpoint payload: empty payload.",
                    code="CHECKPOINT_CORRUPTED",
                    context={"project_id": str(project_id), "checkpoint_id": str(checkpoint.id)},
                )

            try:
                restored_state = WorkflowState.from_checkpoint_payload(checkpoint.state_payload)
            except (PydanticValidationError, ValueError, TypeError) as exc:
                self._mark_corrupted_checkpoint(
                    session,
                    project_id=project_id,
                    run_id=run.id if run is not None else None,
                    checkpoint_id=checkpoint.id,
                    error=str(exc),
                )
                raise RecoveryError(
                    f"Corrupted workflow checkpoint payload: {exc}",
                    code="CHECKPOINT_CORRUPTED",
                    context={"project_id": str(project_id), "checkpoint_id": str(checkpoint.id)},
                ) from exc
            checkpoint_stage = checkpoint.stage

        non_terminal_statuses = {
            "claimed",
            "in_progress",
            "verifying",
            "verified",
            "integrating",
            "blocked",
        }
        actions: list[RecoveryAction] = []
        blocked_task_ids: list[str] = []
        reset_task_ids: list[str] = []

        for task in self._task_repo.list_for_project(session, project_id):
            if task.status not in non_terminal_statuses:
                continue
            action = self.evaluate_stale_task(
                repo_root=repo_root,
                task_id=str(task.id),
                status=task.status,
            )
            actions.append(action)
            if action.new_status != task.status:
                task.status = action.new_status
                if action.new_status in {"pending", "blocked"}:
                    task.claimed_by = None
                    task.claimed_at = None
                if action.new_status == "pending":
                    reset_task_ids.append(str(task.id))
            elif action.new_status == "blocked":
                task.claimed_by = None
                task.claimed_at = None
            if action.new_status == "blocked":
                blocked_task_ids.append(str(task.id))

            self._log_repo.append(
                session,
                project_id=project_id,
                task_id=task.id,
                agent_role="recovery_manager",
                action="task_recovery",
                status=action.new_status,
                details=action.model_dump(mode="json"),
            )

        if restored_state is not None:
            base_stage = restored_state.stage
        elif run is not None:
            try:
                base_stage = WorkflowStage(run.current_stage)
            except ValueError:
                base_stage = WorkflowStage.INIT
        else:
            try:
                base_stage = WorkflowStage(project.lifecycle_stage)
            except ValueError:
                base_stage = WorkflowStage.INIT

        if base_stage in {
            WorkflowStage.IMPLEMENT,
            WorkflowStage.VERIFY,
            WorkflowStage.INTEGRATE,
        }:
            resume_stage = WorkflowStage.DISPATCH
        else:
            resume_stage = base_stage

        self._log_repo.append(
            session,
            project_id=project_id,
            agent_role="recovery_manager",
            action="project_recovered",
            status="ok",
            details={
                "run_id": str(run.id) if run is not None else None,
                "checkpoint_stage": checkpoint_stage,
                "resume_stage": resume_stage.value,
                "action_count": len(actions),
                "reset_task_ids": reset_task_ids,
                "blocked_task_ids": blocked_task_ids,
            },
        )
        session.flush()

        summary = (
            f"Recovered project {project_id}: resume_stage={resume_stage.value}, "
            f"{len(actions)} task(s) evaluated, {len(reset_task_ids)} reset, "
            f"{len(blocked_task_ids)} blocked."
        )
        return RecoveryPlan(
            project_id=project_id,
            run_id=run.id if run is not None else None,
            checkpoint_verified=True,
            checkpoint_stage=checkpoint_stage,
            resume_stage=resume_stage,
            actions=actions,
            blocked_task_ids=blocked_task_ids,
            reset_task_ids=reset_task_ids,
            summary=summary,
        )
