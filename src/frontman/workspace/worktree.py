import subprocess
import threading
from pathlib import Path

from pydantic import BaseModel

_REPO_LOCKS_GUARD = threading.Lock()
_REPO_LOCKS: dict[Path, threading.Lock] = {}


def _get_repo_lock(repo_root: Path) -> threading.Lock:
    key = repo_root.resolve()
    with _REPO_LOCKS_GUARD:
        lock = _REPO_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _REPO_LOCKS[key] = lock
        return lock


class WorktreeError(Exception):
    pass


class WorktreeInfo(BaseModel):
    task_id: str
    branch_name: str
    path: Path
    is_dirty: bool
    head_commit: str | None


class GitWorktreeManager:
    def _run_git(self, repo_root: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
        proc = subprocess.run(
            ["git", *args],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            shell=False,
            check=False,
        )
        if proc.returncode != 0:
            raise WorktreeError(f"git {' '.join(args)} failed: {proc.stderr.strip()}")
        return proc

    def _branch_exists(self, repo_root: Path, branch: str) -> bool:
        proc = subprocess.run(
            ["git", "show-ref", "--verify", "--quiet", f"refs/heads/{branch}"],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            shell=False,
            check=False,
        )
        return proc.returncode == 0

    def worktree_path_for(self, repo_root: Path, task_id: str) -> Path:
        return (repo_root / ".worktrees" / f"task-{task_id}").resolve()

    def branch_name_for(self, task_id: str) -> str:
        return f"frontman/task-{task_id}"

    def create_worktree(
        self, repo_root: Path, task_id: str, base_branch: str = "main"
    ) -> WorktreeInfo:
        wt_path = self.worktree_path_for(repo_root, task_id)
        branch = self.branch_name_for(task_id)
        with _get_repo_lock(repo_root):
            self._run_git(repo_root, ["worktree", "prune"])
            registered_paths = {info.path.resolve() for info in self.list_worktrees(repo_root)}
            is_registered = wt_path.resolve() in registered_paths

            if wt_path.exists():
                if not wt_path.is_dir():
                    raise WorktreeError(f"Worktree path exists and is not a directory: {wt_path}")
                if is_registered and (wt_path / ".git").exists():
                    return self.inspect_worktree(repo_root, task_id)
                if any(wt_path.iterdir()):
                    raise WorktreeError(
                        f"Worktree path '{wt_path}' exists with unexpected non-worktree files."
                    )
                wt_path.rmdir()

            wt_path.parent.mkdir(parents=True, exist_ok=True)
            if self._branch_exists(repo_root, branch):
                self._run_git(repo_root, ["worktree", "add", str(wt_path), branch])
            else:
                self._run_git(
                    repo_root, ["worktree", "add", "-b", branch, str(wt_path), base_branch]
                )
            return self.inspect_worktree(repo_root, task_id)

    def inspect_worktree(self, repo_root: Path, task_id: str) -> WorktreeInfo:
        wt_path = self.worktree_path_for(repo_root, task_id)
        if not wt_path.exists():
            raise WorktreeError(f"Worktree does not exist for task {task_id}")
        status = self._run_git(wt_path, ["status", "--porcelain"]).stdout.strip()
        head = self._run_git(wt_path, ["rev-parse", "HEAD"]).stdout.strip()
        return WorktreeInfo(
            task_id=task_id,
            branch_name=self.branch_name_for(task_id),
            path=wt_path,
            is_dirty=bool(status),
            head_commit=head or None,
        )

    def remove_worktree(self, repo_root: Path, task_id: str, *, force: bool = False) -> None:
        with _get_repo_lock(repo_root):
            info = self.inspect_worktree(repo_root, task_id)
            if info.is_dirty and not force:
                raise WorktreeError(
                    f"Worktree for task {task_id} has uncommitted changes; "
                    "preserving for inspection."
                )
            args = ["worktree", "remove"]
            if force:
                args.append("--force")
            args.append(str(info.path))
            self._run_git(repo_root, args)

    def list_worktrees(self, repo_root: Path) -> list[WorktreeInfo]:
        output = self._run_git(repo_root, ["worktree", "list", "--porcelain"]).stdout
        worktrees: list[WorktreeInfo] = []
        current_path: Path | None = None
        current_head: str | None = None
        current_branch: str = ""

        def _flush() -> None:
            nonlocal current_path, current_head, current_branch
            if current_path is None:
                return
            branch_name = current_branch or "HEAD"
            if branch_name.startswith("frontman/task-"):
                task_id = branch_name[len("frontman/task-") :]
            else:
                task_id = current_path.name
            is_dirty = False
            if current_path.is_dir():
                status = self._run_git(current_path, ["status", "--porcelain"]).stdout.strip()
                is_dirty = bool(status)
            worktrees.append(
                WorktreeInfo(
                    task_id=task_id,
                    branch_name=branch_name,
                    path=current_path.resolve(),
                    is_dirty=is_dirty,
                    head_commit=current_head,
                )
            )
            current_path = None
            current_head = None
            current_branch = ""

        for raw_line in output.splitlines():
            line = raw_line.strip()
            if not line:
                _flush()
                continue
            if line.startswith("worktree "):
                current_path = Path(line[len("worktree ") :].strip())
            elif line.startswith("HEAD "):
                current_head = line[len("HEAD ") :].strip() or None
            elif line.startswith("branch "):
                ref = line[len("branch ") :].strip()
                if ref.startswith("refs/heads/"):
                    current_branch = ref[len("refs/heads/") :]
                else:
                    current_branch = ref

        _flush()
        return worktrees

    def _has_git_user_config(self, repo_path: Path) -> bool:
        for key in ("user.name", "user.email"):
            proc = subprocess.run(
                ["git", "config", "--get", key],
                cwd=str(repo_path),
                capture_output=True,
                text=True,
                shell=False,
                check=False,
            )
            if proc.returncode != 0 or not proc.stdout.strip():
                return False
        return True

    def commit_changes(self, worktree_path: Path, message: str) -> str | None:
        if not worktree_path.is_dir():
            raise WorktreeError(f"Worktree path does not exist: {worktree_path}")
        if not message.strip():
            raise WorktreeError("Commit message must not be empty.")

        self._run_git(worktree_path, ["add", "-A"])
        status = self._run_git(worktree_path, ["status", "--porcelain"]).stdout.strip()
        if not status:
            return None

        commit_args: list[str] = []
        if not self._has_git_user_config(worktree_path):
            commit_args.extend(
                [
                    "-c",
                    "user.name=FRONTMAN Bot",
                    "-c",
                    "user.email=frontman@local.invalid",
                ]
            )
        commit_args.extend(["commit", "-m", message])
        self._run_git(worktree_path, commit_args)
        head = self._run_git(worktree_path, ["rev-parse", "HEAD"]).stdout.strip()
        return head or None

    def cleanup_merged_worktrees(
        self, repo_root: Path, target_branch: str = "frontman/integration"
    ) -> list[str]:
        with _get_repo_lock(repo_root):
            self._run_git(repo_root, ["rev-parse", "--verify", target_branch])
            merged_output = self._run_git(repo_root, ["branch", "--merged", target_branch]).stdout
            merged_branches = {
                line.lstrip("*+ ").strip() for line in merged_output.splitlines() if line.strip()
            }

            repo_resolved = repo_root.resolve()
            removed: list[str] = []
            for info in self.list_worktrees(repo_root):
                if info.path.resolve() == repo_resolved:
                    continue
                if not info.branch_name.startswith("frontman/task-"):
                    continue
                if info.branch_name == target_branch:
                    continue
                if info.branch_name not in merged_branches:
                    continue
                if info.is_dirty:
                    continue

                self._run_git(repo_root, ["worktree", "remove", str(info.path)])
                self._run_git(repo_root, ["branch", "-D", info.branch_name])
                removed.append(info.branch_name)

            return removed

    def ensure_integration_branch(
        self,
        repo_root: Path,
        base_branch: str = "main",
        integration_branch: str = "frontman/integration",
    ) -> str:
        with _get_repo_lock(repo_root):
            existing = self._run_git(
                repo_root, ["branch", "--list", integration_branch]
            ).stdout.strip()
            if not existing:
                self._run_git(repo_root, ["branch", integration_branch, base_branch])
            return integration_branch
