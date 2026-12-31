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
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo_root, check=True, capture_output=True)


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


def test_list_commit_and_cleanup_merged_worktrees(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)

    mgr = GitWorktreeManager()
    integration = mgr.ensure_integration_branch(repo)

    wt1 = mgr.create_worktree(repo, "t1", base_branch=integration)
    wt2 = mgr.create_worktree(repo, "t2", base_branch=integration)
    wt3 = mgr.create_worktree(repo, "t3", base_branch=integration)

    listed = mgr.list_worktrees(repo)
    branches = {item.branch_name for item in listed}
    assert {"main", "frontman/task-t1", "frontman/task-t2", "frontman/task-t3"}.issubset(branches)

    # Clean worktree commit returns None
    assert mgr.commit_changes(wt1.path, "empty") is None

    # Commit t1 using local author fallback when global/system config are disabled
    subprocess.run(["git", "config", "--unset", "user.name"], cwd=repo, check=False)
    subprocess.run(["git", "config", "--unset", "user.email"], cwd=repo, check=False)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "no_gitconfig"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")

    (wt1.path / "feature.py").write_text("x = 1\n", encoding="utf-8")
    sha1 = mgr.commit_changes(wt1.path, "feat: add feature")
    assert sha1 is not None

    # Make t2 dirty on a merged branch, and t3 unmerged with a new commit
    (wt2.path / "uncommitted.txt").write_text("dirty", encoding="utf-8")
    (wt3.path / "unmerged.py").write_text("y = 2\n", encoding="utf-8")
    sha3 = mgr.commit_changes(wt3.path, "feat: unmerged work")
    assert sha3 is not None

    # Merge t1 into integration via a temporary integration worktree
    int_wt = repo / ".worktrees" / "_integration"
    subprocess.run(
        ["git", "worktree", "add", str(int_wt), integration],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=Test User",
            "-c",
            "user.email=test@example.com",
            "merge",
            "--no-ff",
            "frontman/task-t1",
            "-m",
            "merge t1",
        ],
        cwd=int_wt,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "worktree", "remove", str(int_wt)],
        cwd=repo,
        check=True,
        capture_output=True,
    )

    removed = mgr.cleanup_merged_worktrees(repo, target_branch=integration)
    assert removed == ["frontman/task-t1"]
    assert not wt1.path.exists()
    # Dirty t2 (even though merged at base) and unmerged t3 must remain intact
    assert wt2.path.exists()
    assert mgr.inspect_worktree(repo, "t2").is_dirty is True
    assert wt3.path.exists()
