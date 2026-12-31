import subprocess
from pathlib import Path
from uuid import uuid4

from frontman.orchestrator import (
    IntegrationCoordinator,
    RecoveryManager,
    WorkflowStage,
    WorkflowState,
)
from frontman.workspace import GitWorktreeManager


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
    subprocess.run(["git", "add", "app.txt"], cwd=repo_root, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo_root, check=True, capture_output=True)


def test_workflow_state_defaults() -> None:
    state = WorkflowState(project_id=uuid4())
    assert state.stage == WorkflowStage.INIT


def test_delivery_requires_approval(tmp_path: Path) -> None:
    coord = IntegrationCoordinator()
    res = coord.deliver_to_main(tmp_path, delivery_approved=False)
    assert res.merged is False
    assert "approval" in res.message.lower()


def test_integration_and_conflict_preservation(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)

    wt_mgr = GitWorktreeManager()
    t1 = wt_mgr.create_worktree(repo, "t1")
    (t1.path / "app.txt").write_text("from t1\n", encoding="utf-8")
    subprocess.run(["git", "add", "app.txt"], cwd=t1.path, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "t1"], cwd=t1.path, check=True, capture_output=True)

    t2 = wt_mgr.create_worktree(repo, "t2")
    (t2.path / "app.txt").write_text("from t2\n", encoding="utf-8")
    subprocess.run(["git", "add", "app.txt"], cwd=t2.path, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "t2"], cwd=t2.path, check=True, capture_output=True)

    coord = IntegrationCoordinator(worktree_mgr=wt_mgr)
    res1 = coord.integrate_task_branch(repo, "t1")
    assert res1.merged is True

    res2 = coord.integrate_task_branch(repo, "t2")
    assert res2.merged is False
    assert res2.conflict is True
    assert t2.path.exists()


def test_recovery_manager_states(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)
    wt_mgr = GitWorktreeManager()
    t1 = wt_mgr.create_worktree(repo, "t1")
    (t1.path / "wip.txt").write_text("dirty", encoding="utf-8")

    rec = RecoveryManager(worktree_mgr=wt_mgr)
    assert (
        rec.evaluate_stale_task(repo_root=repo, task_id="x", status="claimed").new_status
        == "pending"
    )
    assert (
        rec.evaluate_stale_task(repo_root=repo, task_id="x", status="blocked").new_status
        == "blocked"
    )
    assert (
        rec.evaluate_stale_task(repo_root=repo, task_id="x", status="verifying").new_status
        == "verifying"
    )
    assert (
        rec.evaluate_stale_task(repo_root=repo, task_id="t1", status="in_progress").new_status
        == "blocked"
    )
