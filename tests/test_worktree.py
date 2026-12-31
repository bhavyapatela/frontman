import subprocess
from pathlib import Path

import pytest

from frontman.workspace import GitWorktreeManager, WorktreeError


def _init_repo(repo_root: Path) -> None:
    subprocess.run(["git", "init", "-b", "main"], cwd=repo_root, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "test@example.com"],
        cwd=repo_root,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Test User"],
        cwd=repo_root,
        check=True,
        capture_output=True,
    )
    (repo_root / "README.md").write_text("# Demo\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=repo_root, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", "init"], cwd=repo_root, check=True, capture_output=True
    )


def test_worktree_lifecycle_and_dirty_preservation(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)

    mgr = GitWorktreeManager()
    assert mgr.ensure_integration_branch(repo) == "frontman/integration"

    info = mgr.create_worktree(repo, "t1")
    assert info.branch_name == "frontman/task-t1"
    assert info.is_dirty is False

    (info.path / "dirty.txt").write_text("wip", encoding="utf-8")
    dirty_info = mgr.inspect_worktree(repo, "t1")
    assert dirty_info.is_dirty is True

    with pytest.raises(WorktreeError, match="uncommitted changes"):
        mgr.remove_worktree(repo, "t1")

    mgr.remove_worktree(repo, "t1", force=True)
    assert not info.path.exists()
