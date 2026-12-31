import subprocess
import threading
from pathlib import Path

from pydantic import BaseModel

_TRUNCATION_MARKER = "\n...[truncated]"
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


class WorktreeDiffSummary(BaseModel):
    task_id: str
    branch_name: str
    worktree_path: Path
    base_branch: str
    changed_files: list[str]
    diff_stat: str
    patch: str
    truncated: bool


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

    def _ref_exists(self, repo_root: Path, ref: str) -> bool:
        proc = subprocess.run(
            ["git", "rev-parse", "--verify", "--quiet", ref],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            shell=False,
            check=False,
        )
        return proc.returncode == 0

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

    def get_worktree_diff(
        self,
        repo_root: Path,
        task_id: str,
        *,
        base_branch: str = "frontman/integration",
        max_chars: int = 20_000,
    ) -> WorktreeDiffSummary:
        if max_chars <= 0:
            raise WorktreeError("max_chars must be a positive integer.")

        if self._ref_exists(repo_root, base_branch):
            resolved_base = base_branch
        elif base_branch != "main" and self._ref_exists(repo_root, "main"):
            resolved_base = "main"
        else:
            raise WorktreeError(f"Base branch '{base_branch}' does not exist.")

        wt_path = self.worktree_path_for(repo_root, task_id)
        branch = self.branch_name_for(task_id)
        has_worktree = wt_path.is_dir() and (wt_path / ".git").exists()
        has_branch = self._branch_exists(repo_root, branch)
        if not has_worktree and not has_branch:
            raise WorktreeError(f"No worktree or branch exists for task {task_id}.")

        diff_cwd = repo_root if has_branch else wt_path
        target_ref = branch if has_branch else "HEAD"
        diff_range = f"{resolved_base}...{target_ref}"

        committed_name_out = self._run_git(diff_cwd, ["diff", "--name-only", diff_range]).stdout
        committed_files = [line.strip() for line in committed_name_out.splitlines() if line.strip()]
        committed_stat = self._run_git(diff_cwd, ["diff", "--stat", diff_range]).stdout.strip()
        committed_patch = self._run_git(diff_cwd, ["diff", diff_range]).stdout.strip()

        uncommitted_files: list[str] = []
        uncommitted_stat = ""
        uncommitted_patch = ""
        untracked_files: list[str] = []
        untracked_stat_lines: list[str] = []
        untracked_patches: list[str] = []

        if has_worktree:
            uncommitted_name_out = self._run_git(wt_path, ["diff", "--name-only", "HEAD"]).stdout
            uncommitted_files = [
                line.strip() for line in uncommitted_name_out.splitlines() if line.strip()
            ]
            uncommitted_stat = self._run_git(wt_path, ["diff", "--stat", "HEAD"]).stdout.strip()
            uncommitted_patch = self._run_git(wt_path, ["diff", "HEAD"]).stdout.strip()
            untracked_files = [
                line.strip()
                for line in self._run_git(
                    wt_path, ["ls-files", "--others", "--exclude-standard"]
                ).stdout.splitlines()
                if line.strip()
            ]
            for rel in untracked_files:
                untracked_stat_lines.append(f" {rel} | untracked")
                file_path = wt_path / rel
                if file_path.is_file():
                    raw_bytes = file_path.read_bytes()
                    if b"\x00" in raw_bytes:
                        body = "Binary file differs"
                    else:
                        text = raw_bytes.decode("utf-8", errors="replace")
                        lines = text.splitlines()
                        added = "\n".join(f"+{line}" for line in lines)
                        body = f"@@ -0,0 +1,{len(lines)} @@\n{added}" if lines else ""
                    untracked_patches.append(
                        f"diff --git a/{rel} b/{rel}\n"
                        f"new file mode 100644\n"
                        f"--- /dev/null\n"
                        f"+++ b/{rel}\n"
                        f"{body}".rstrip()
                    )

        seen: set[str] = set()
        changed_files: list[str] = []
        for rel in [*committed_files, *uncommitted_files, *untracked_files]:
            if rel and rel not in seen:
                seen.add(rel)
                changed_files.append(rel)

        stat_parts = [
            s for s in (committed_stat, uncommitted_stat, "\n".join(untracked_stat_lines)) if s
        ]
        diff_stat = "\n".join(stat_parts)

        patch_parts = [
            p for p in (committed_patch, uncommitted_patch, "\n\n".join(untracked_patches)) if p
        ]
        patch = "\n\n".join(patch_parts)
        truncated = False
        if len(patch) > max_chars:
            truncated = True
            if max_chars <= len(_TRUNCATION_MARKER):
                patch = patch[:max_chars]
            else:
                patch = patch[: max_chars - len(_TRUNCATION_MARKER)] + _TRUNCATION_MARKER

        return WorktreeDiffSummary(
            task_id=task_id,
            branch_name=branch,
            worktree_path=wt_path,
            base_branch=resolved_base,
            changed_files=changed_files,
            diff_stat=diff_stat,
            patch=patch,
            truncated=truncated,
        )
