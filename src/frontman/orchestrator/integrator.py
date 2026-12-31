import asyncio
import subprocess
import threading
from pathlib import Path

from pydantic import BaseModel

from frontman.agents.contracts import VerificationDecision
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
    ) -> None:
        self._worktree_mgr = worktree_mgr or GitWorktreeManager()
        self._verifier = verifier or VerificationRunner()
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

    def integrate_task_branch(
        self,
        repo_root: Path,
        task_id: str,
        *,
        base_branch: str = "main",
        integration_branch: str = "frontman/integration",
    ) -> IntegrationResult:
        with self._thread_lock:
            return self._integrate_task_branch_locked(
                repo_root,
                task_id,
                base_branch=base_branch,
                integration_branch=integration_branch,
            )

    def _integrate_task_branch_locked(
        self,
        repo_root: Path,
        task_id: str,
        *,
        base_branch: str = "main",
        integration_branch: str = "frontman/integration",
    ) -> IntegrationResult:
        integ_wt, err = self._ensure_integration_worktree(
            repo_root,
            base_branch=base_branch,
            integration_branch=integration_branch,
        )
        if integ_wt is None:
            return IntegrationResult(merged=False, message=err or "Integration worktree error.")

        task_branch = self._worktree_mgr.branch_name_for(task_id)
        identity_args = self._git_identity_args(integ_wt)
        merge_proc = self._run_git(
            integ_wt, [*identity_args, "merge", "--no-ff", "--no-edit", task_branch]
        )
        if merge_proc.returncode != 0:
            self._run_git(integ_wt, ["merge", "--abort"])
            return IntegrationResult(
                merged=False,
                conflict=True,
                message=f"Merge conflict integrating {task_branch}; task worktree preserved.",
            )

        report = self._verifier.run(integ_wt)
        if report.decision == VerificationDecision.FAIL:
            self._run_git(integ_wt, ["reset", "--hard", "HEAD~1"])
            return IntegrationResult(
                merged=False,
                verification_passed=False,
                message=f"Post-merge verification failed: {report.evidence_summary}",
            )

        head_sha = self._run_git(integ_wt, ["rev-parse", "HEAD"]).stdout.strip() or None
        return IntegrationResult(
            merged=True,
            verification_passed=True,
            message=f"Integrated {task_branch} into {integration_branch}.",
            commit_sha=head_sha,
        )

    async def integrate_task_branch_async(
        self,
        repo_root: Path,
        task_id: str,
        *,
        base_branch: str = "main",
        integration_branch: str = "frontman/integration",
    ) -> IntegrationResult:
        async with self._async_lock:
            return await asyncio.to_thread(
                self.integrate_task_branch,
                repo_root,
                task_id,
                base_branch=base_branch,
                integration_branch=integration_branch,
            )

    def deliver_to_main(
        self,
        repo_root: Path,
        *,
        main_branch: str = "main",
        integration_branch: str = "frontman/integration",
        delivery_approved: bool = False,
    ) -> IntegrationResult:
        with self._thread_lock:
            if not delivery_approved:
                return IntegrationResult(
                    merged=False,
                    message="Final delivery approval is required before merging to main.",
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
