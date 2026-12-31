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
