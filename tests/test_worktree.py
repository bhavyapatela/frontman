import concurrent.futures
import shutil
import subprocess
from pathlib import Path

import pytest

from frontman.workspace import GitWorktreeManager, WorktreeError
from frontman.workspace.worktree import WorktreeDiffSummary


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


def test_create_worktree_idempotent_and_crash_recovery(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)

    mgr = GitWorktreeManager()
    first = mgr.create_worktree(repo, "crash-t1")
    assert first.branch_name == "frontman/task-crash-t1"

    # Idempotent call on existing valid worktree returns same WorktreeInfo
    second = mgr.create_worktree(repo, "crash-t1")
    assert second.path == first.path
    assert second.head_commit == first.head_commit

    # Commit a change on the branch, then simulate a crashed removal of the worktree directory
    (first.path / "saved.txt").write_text("important\n", encoding="utf-8")
    saved_sha = mgr.commit_changes(first.path, "feat: save progress")
    assert saved_sha is not None

    shutil.rmtree(first.path)
    assert not first.path.exists()

    # Re-creating attaches the existing branch after pruning stale metadata
    reattached = mgr.create_worktree(repo, "crash-t1")
    assert reattached.path == first.path
    assert reattached.head_commit == saved_sha
    assert (reattached.path / "saved.txt").read_text(encoding="utf-8") == "important\n"

    # Empty leftover directory (no .git, unregistered) is cleaned and replaced
    empty_wt = mgr.worktree_path_for(repo, "empty-stub")
    empty_wt.mkdir(parents=True)
    stub_info = mgr.create_worktree(repo, "empty-stub")
    assert (stub_info.path / ".git").exists()

    # Non-empty unexpected directory fails closed with WorktreeError
    dirty_stub = mgr.worktree_path_for(repo, "bad-stub")
    dirty_stub.mkdir(parents=True)
    (dirty_stub / "unexpected.txt").write_text("keep me", encoding="utf-8")
    with pytest.raises(WorktreeError, match="unexpected non-worktree files"):
        mgr.create_worktree(repo, "bad-stub")
    assert (dirty_stub / "unexpected.txt").read_text(encoding="utf-8") == "keep me"


def test_concurrent_worktree_creation_is_thread_safe(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)

    mgr = GitWorktreeManager()
    integration = mgr.ensure_integration_branch(repo)
    task_ids = ["c1", "c2", "c3", "c4", "c1", "c2"]

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        results = list(
            pool.map(lambda tid: mgr.create_worktree(repo, tid, base_branch=integration), task_ids)
        )

    assert len(results) == len(task_ids)
    for tid, info in zip(task_ids, results, strict=True):
        assert info.branch_name == f"frontman/task-{tid}"
        assert (info.path / ".git").exists()


def test_get_worktree_diff_committed_uncommitted_fallback_and_truncation(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)

    mgr = GitWorktreeManager()

    # Missing task raises WorktreeError
    with pytest.raises(WorktreeError):
        mgr.get_worktree_diff(repo, "missing-task")

    # Missing base_branch without main fallback raises WorktreeError
    with pytest.raises(WorktreeError):
        mgr.get_worktree_diff(repo, "missing-task", base_branch="nonexistent")

    # Falls back to 'main' when 'frontman/integration' does not exist yet
    wt = mgr.create_worktree(repo, "diff-t1", base_branch="main")
    (wt.path / "committed.py").write_text("VALUE = 1\n", encoding="utf-8")
    mgr.commit_changes(wt.path, "feat: committed change")

    # Also add uncommitted modification and an untracked file
    (wt.path / "README.md").write_text("# Demo\nUpdated\n", encoding="utf-8")
    (wt.path / "untracked.py").write_text("EXTRA = 2\n", encoding="utf-8")

    summary = mgr.get_worktree_diff(repo, "diff-t1")
    assert isinstance(summary, WorktreeDiffSummary)
    assert summary.task_id == "diff-t1"
    assert summary.branch_name == "frontman/task-diff-t1"
    assert summary.base_branch == "main"
    assert summary.truncated is False
    assert set(summary.changed_files) == {"committed.py", "README.md", "untracked.py"}
    assert "committed.py" in summary.diff_stat
    assert "untracked.py" in summary.diff_stat
    assert "VALUE = 1" in summary.patch
    assert "Updated" in summary.patch
    assert "+EXTRA = 2" in summary.patch

    # Once frontman/integration exists, it is preferred as base_branch
    mgr.ensure_integration_branch(repo)
    int_summary = mgr.get_worktree_diff(repo, "diff-t1")
    assert int_summary.base_branch == "frontman/integration"

    # Truncation strictly bounds patch length
    bounded = mgr.get_worktree_diff(repo, "diff-t1", max_chars=80)
    assert bounded.truncated is True
    assert len(bounded.patch) <= 80
    assert bounded.patch.endswith("...[truncated]")

    # Works even if worktree directory is removed while branch remains
    mgr.remove_worktree(repo, "diff-t1", force=True)
    branch_only = mgr.get_worktree_diff(repo, "diff-t1")
    assert branch_only.changed_files == ["committed.py"]
    assert "VALUE = 1" in branch_only.patch
