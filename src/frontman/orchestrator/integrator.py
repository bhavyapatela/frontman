import asyncio
import subprocess
import threading
import uuid
from pathlib import Path

from pydantic import BaseModel
from sqlalchemy.orm import Session

from frontman.agents.contracts import (
    AgentContext,
    AgentStatus,
    SecurityReviewInput,
    VerificationDecision,
)
from frontman.agents.security_reviewer import SecurityReviewerAgent
from frontman.db.repositories import ApprovalGateRepository
from frontman.orchestrator.approvals import ApprovalError, ApprovalManager, GateType
from frontman.verification.runner import VerificationRunner
from frontman.workspace.worktree import GitWorktreeManager


class IntegrationResult(BaseModel):
    merged: bool
    conflict: bool = False
    verification_passed: bool = False
    security_passed: bool = True
    high_risk_detected: bool = False
    message: str
    commit_sha: str | None = None


class IntegrationCoordinator:
    def __init__(
        self,
        worktree_mgr: GitWorktreeManager | None = None,
        verifier: VerificationRunner | None = None,
        security_reviewer: SecurityReviewerAgent | None = None,
        approval_manager: ApprovalManager | None = None,
    ) -> None:
        self._worktree_mgr = worktree_mgr or GitWorktreeManager()
        self._verifier = verifier or VerificationRunner()
        self._security_reviewer = security_reviewer
        self._approval_manager = approval_manager
        self._thread_lock = threading.Lock()
        self._async_lock = asyncio.Lock()

    @property
    def integration_lock(self) -> asyncio.Lock:
        return self._async_lock

    def _run_git(self, cwd: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", *args],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            shell=False,
            check=False,
        )

    def _git_identity_args(self, cwd: Path) -> list[str]:
        for key in ("user.name", "user.email"):
            proc = self._run_git(cwd, ["config", "--get", key])
            if proc.returncode != 0 or not proc.stdout.strip():
                return [
                    "-c",
                    "user.name=FRONTMAN Bot",
                    "-c",
                    "user.email=frontman@local.invalid",
                ]
        return []

    def _ensure_integration_worktree(
        self,
        repo_root: Path,
        *,
        base_branch: str,
        integration_branch: str,
    ) -> tuple[Path | None, str | None]:
        self._worktree_mgr.ensure_integration_branch(
            repo_root, base_branch=base_branch, integration_branch=integration_branch
        )
        integ_wt = (repo_root / ".worktrees" / "_integration").resolve()
        if not integ_wt.exists():
            integ_wt.parent.mkdir(parents=True, exist_ok=True)
            add_proc = self._run_git(
                repo_root, ["worktree", "add", str(integ_wt), integration_branch]
            )
            if add_proc.returncode != 0:
                return None, f"Failed to prepare integration worktree: {add_proc.stderr.strip()}"
        return integ_wt, None

    def _changed_files_in_last_commit(self, integ_wt: Path) -> list[str]:
        proc = self._run_git(integ_wt, ["diff", "--name-only", "HEAD~1", "HEAD"])
        if proc.returncode != 0:
            return []
        return [line.strip() for line in proc.stdout.splitlines() if line.strip()]

    def _rollback_last_merge(self, integ_wt: Path) -> None:
        with self._thread_lock:
            self._run_git(integ_wt, ["reset", "--hard", "HEAD~1"])

    def integrate_task_branch(
        self,
        repo_root: Path,
        task_id: str,
        *,
        base_branch: str = "main",
        integration_branch: str = "frontman/integration",
        changed_files: list[str] | None = None,
        project_id: uuid.UUID | None = None,
    ) -> IntegrationResult:
        with self._thread_lock:
            result, integ_wt, merged_files = self._merge_and_verify_locked(
                repo_root,
                task_id,
                base_branch=base_branch,
                integration_branch=integration_branch,
                changed_files=changed_files,
            )

        if not result.merged or integ_wt is None or self._security_reviewer is None:
            return result

        try:
            asyncio.get_running_loop()
        except RuntimeError:
            sec_out = asyncio.run(
                self._security_reviewer.run(
                    SecurityReviewInput(
                        context=AgentContext(project_id=project_id or uuid.uuid4()),
                        instructions=f"Post-merge security scan for task {task_id}.",
                        worktree_path=str(integ_wt),
                        changed_files=merged_files,
                    )
                )
            )
            if sec_out.decision != VerificationDecision.PASS or (
                sec_out.status == AgentStatus.FAILED
            ):
                self._rollback_last_merge(integ_wt)
                summary = "; ".join(f.message for f in sec_out.findings) or "Security findings"
                return IntegrationResult(
                    merged=False,
                    verification_passed=False,
                    security_passed=False,
                    high_risk_detected=True,
                    message=f"Post-merge security review failed: {summary}",
                )
        return result

    def _merge_and_verify_locked(
        self,
        repo_root: Path,
        task_id: str,
        *,
        base_branch: str = "main",
        integration_branch: str = "frontman/integration",
        changed_files: list[str] | None = None,
    ) -> tuple[IntegrationResult, Path | None, list[str]]:
        integ_wt, err = self._ensure_integration_worktree(
            repo_root,
            base_branch=base_branch,
            integration_branch=integration_branch,
        )
        if integ_wt is None:
            return (
                IntegrationResult(merged=False, message=err or "Integration worktree error."),
                None,
                [],
            )

        task_branch = self._worktree_mgr.branch_name_for(task_id)
        identity_args = self._git_identity_args(integ_wt)
        merge_proc = self._run_git(
            integ_wt, [*identity_args, "merge", "--no-ff", "--no-edit", task_branch]
        )
        if merge_proc.returncode != 0:
            self._run_git(integ_wt, ["merge", "--abort"])
            return (
                IntegrationResult(
                    merged=False,
                    conflict=True,
                    message=f"Merge conflict integrating {task_branch}; task worktree preserved.",
                ),
                None,
                [],
            )

        report = self._verifier.run(integ_wt)
        if report.decision == VerificationDecision.FAIL:
            self._run_git(integ_wt, ["reset", "--hard", "HEAD~1"])
            return (
                IntegrationResult(
                    merged=False,
                    verification_passed=False,
                    message=f"Post-merge verification failed: {report.evidence_summary}",
                ),
                None,
                [],
            )

        merged_files = (
            list(changed_files)
            if changed_files is not None
            else self._changed_files_in_last_commit(integ_wt)
        )
        head_sha = self._run_git(integ_wt, ["rev-parse", "HEAD"]).stdout.strip() or None
        return (
            IntegrationResult(
                merged=True,
                verification_passed=True,
                security_passed=True,
                message=f"Integrated {task_branch} into {integration_branch}.",
                commit_sha=head_sha,
            ),
            integ_wt,
            merged_files,
        )

    async def integrate_task_branch_async(
        self,
        repo_root: Path,
        task_id: str,
        *,
        base_branch: str = "main",
        integration_branch: str = "frontman/integration",
        changed_files: list[str] | None = None,
        project_id: uuid.UUID | None = None,
    ) -> IntegrationResult:
        async with self._async_lock:

            def _step() -> tuple[IntegrationResult, Path | None, list[str]]:
                with self._thread_lock:
                    return self._merge_and_verify_locked(
                        repo_root,
                        task_id,
                        base_branch=base_branch,
                        integration_branch=integration_branch,
                        changed_files=changed_files,
                    )

            result, integ_wt, merged_files = await asyncio.to_thread(_step)
            if not result.merged or integ_wt is None or self._security_reviewer is None:
                return result

            sec_out = await self._security_reviewer.run(
                SecurityReviewInput(
                    context=AgentContext(project_id=project_id or uuid.uuid4()),
                    instructions=f"Post-merge security scan for task {task_id}.",
                    worktree_path=str(integ_wt),
                    changed_files=merged_files,
                )
            )
            if sec_out.decision != VerificationDecision.PASS or (
                sec_out.status == AgentStatus.FAILED
            ):
                await asyncio.to_thread(self._rollback_last_merge, integ_wt)
                summary = "; ".join(f.message for f in sec_out.findings) or "Security findings"
                return IntegrationResult(
                    merged=False,
                    verification_passed=False,
                    security_passed=False,
                    high_risk_detected=True,
                    message=f"Post-merge security review failed: {summary}",
                )
            return result

    def cleanup_merged_worktrees(
        self,
        repo_root: Path,
        *,
        target_branch: str = "frontman/integration",
    ) -> list[str]:
        with self._thread_lock:
            return self._worktree_mgr.cleanup_merged_worktrees(
                repo_root,
                target_branch=target_branch,
            )

    def deliver_to_main(
        self,
        repo_root: Path,
        *,
        main_branch: str = "main",
        integration_branch: str = "frontman/integration",
        delivery_approved: bool = False,
        session: Session | None = None,
        gate_id: uuid.UUID | None = None,
        project_id: uuid.UUID | None = None,
    ) -> IntegrationResult:
        with self._thread_lock:
            if not delivery_approved and gate_id is None:
                return IntegrationResult(
                    merged=False,
                    message="Final delivery approval is required before merging to main.",
                )

            if gate_id is not None:
                manager = self._approval_manager or ApprovalManager()
                try:
                    manager.require_approved_gate(
                        session,
                        gate_id,
                        expected_gate_type=GateType.FINAL_DELIVERY,
                    )
                except ApprovalError as exc:
                    return IntegrationResult(merged=False, message=str(exc))
            elif session is not None and project_id is not None:
                gates = ApprovalGateRepository().list_for_project(session, project_id)
                has_approved = any(
                    g.gate_type == GateType.FINAL_DELIVERY.value and g.status == "approved"
                    for g in gates
                )
                if not has_approved:
                    return IntegrationResult(
                        merged=False,
                        message="No approved final_delivery gate found for project.",
                    )

            checkout_proc = self._run_git(repo_root, ["checkout", main_branch])
            if checkout_proc.returncode != 0:
                return IntegrationResult(
                    merged=False,
                    message=f"Failed to checkout {main_branch}: {checkout_proc.stderr.strip()}",
                )

            identity_args = self._git_identity_args(repo_root)
            merge_proc = self._run_git(
                repo_root, [*identity_args, "merge", "--no-ff", "--no-edit", integration_branch]
            )
            if merge_proc.returncode != 0:
                self._run_git(repo_root, ["merge", "--abort"])
                return IntegrationResult(
                    merged=False,
                    conflict=True,
                    message=f"Conflict merging {integration_branch} into {main_branch}.",
                )

            head_sha = self._run_git(repo_root, ["rev-parse", "HEAD"]).stdout.strip() or None
            return IntegrationResult(
                merged=True,
                verification_passed=True,
                message=f"Delivered {integration_branch} to {main_branch}.",
                commit_sha=head_sha,
            )
