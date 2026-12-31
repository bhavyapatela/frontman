import subprocess
from pathlib import Path

from frontman.orchestrator.recovery import RecoveryManager
from frontman.workspace.worktree import GitWorktreeManager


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
    (repo_root / "app.txt").write_text("base\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo_root, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo_root, check=True, capture_output=True)


def test_evaluate_stale_task_verified_and_integrating_with_merge_abort(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)

    wt_mgr = GitWorktreeManager()
    wt_mgr.ensure_integration_branch(repo)

    # Create conflicting commits on integration and task branch to leave _integration in MERGE_HEAD
    integ_wt = (repo / ".worktrees" / "_integration").resolve()
    integ_wt.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["git", "worktree", "add", str(integ_wt), "frontman/integration"],
        cwd=repo,
        check=True,
        capture_output=True,
    )

    t1 = wt_mgr.create_worktree(repo, "t1", base_branch="frontman/integration")
    (t1.path / "app.txt").write_text("from t1\n", encoding="utf-8")
    wt_mgr.commit_changes(t1.path, "t1 change")

    (integ_wt / "app.txt").write_text("from integration\n", encoding="utf-8")
    wt_mgr.commit_changes(integ_wt, "integration change")

    # Start a merge without aborting to simulate crash mid-integration
    merge_proc = subprocess.run(
        ["git", "merge", "--no-ff", "--no-edit", t1.branch_name],
        cwd=integ_wt,
        capture_output=True,
        text=True,
        check=False,
    )
    assert merge_proc.returncode != 0
    assert (
        subprocess.run(
            ["git", "rev-parse", "-q", "--verify", "MERGE_HEAD"],
            cwd=integ_wt,
            capture_output=True,
            check=False,
        ).returncode
        == 0
    )

    rec = RecoveryManager(worktree_mgr=wt_mgr)

    verified_action = rec.evaluate_stale_task(repo_root=repo, task_id="t1", status="verified")
    assert verified_action.new_status == "verified"
    assert verified_action.worktree_preserved is True

    integ_action = rec.evaluate_stale_task(repo_root=repo, task_id="t1", status="integrating")
    assert integ_action.new_status == "verified"
    assert integ_action.worktree_preserved is True
    assert "aborted" in integ_action.reason.lower()

    # _integration merge state was aborted cleanly, while task worktree t1 remains intact
    assert (
        subprocess.run(
            ["git", "rev-parse", "-q", "--verify", "MERGE_HEAD"],
            cwd=integ_wt,
            capture_output=True,
            check=False,
        ).returncode
        != 0
    )
    assert t1.path.exists()
    assert (t1.path / "app.txt").read_text(encoding="utf-8") == "from t1\n"

    # Integrating task with missing worktree fails closed to blocked
    missing_action = rec.evaluate_stale_task(
        repo_root=repo,
        task_id="missing-task",
        status="integrating",
    )
    assert missing_action.new_status == "blocked"
    assert missing_action.worktree_preserved is False
