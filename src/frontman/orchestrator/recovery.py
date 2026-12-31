import subprocess
from pathlib import Path

from pydantic import BaseModel

from frontman.workspace.worktree import GitWorktreeManager, WorktreeError


class RecoveryAction(BaseModel):
    task_id: str
    previous_status: str
    new_status: str
    worktree_preserved: bool
    reason: str


class RecoveryManager:
    def __init__(self, worktree_mgr: GitWorktreeManager | None = None) -> None:
        self._worktree_mgr = worktree_mgr or GitWorktreeManager()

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
        if not integ_wt.is_dir():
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
