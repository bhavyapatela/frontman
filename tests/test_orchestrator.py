import asyncio
import subprocess
from pathlib import Path
from uuid import uuid4

import pytest

from frontman.agents.security_reviewer import SecurityReviewerAgent
from frontman.orchestrator import (
    ApprovalManager,
    GateType,
    IntegrationCoordinator,
    RecoveryManager,
    WorkflowStage,
    WorkflowState,
)
from frontman.security.audit import SecurityAuditService
from frontman.verification import VerificationRunner
from frontman.workspace import GitWorktreeManager
from frontman.workspace.runner import CommandResult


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


class _SelectiveRunner:
    def __init__(self, *, fail_if_contains: str | None = None) -> None:
        self._fail_if_contains = fail_if_contains

    def run(self, command: list[str], *, cwd: Path, **_: object) -> CommandResult:
        _ = command
        if self._fail_if_contains is not None and (cwd / self._fail_if_contains).is_file():
            return CommandResult(
                command=command,
                returncode=1,
                stdout="",
                stderr="post-merge verification failure",
            )
        return CommandResult(command=command, returncode=0, stdout="ok", stderr="")


@pytest.mark.asyncio
async def test_serialized_integration_and_post_merge_rollback(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)
    (repo / "tests").mkdir()
    (repo / "src").mkdir()
    (repo / "pyproject.toml").write_text("[tool.ruff]\n[tool.mypy]\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "setup"], cwd=repo, check=True, capture_output=True)

    wt_mgr = GitWorktreeManager()
    wt_mgr.ensure_integration_branch(repo)

    t1 = wt_mgr.create_worktree(repo, "ok-1", base_branch="frontman/integration")
    (t1.path / "good.py").write_text("x = 1\n", encoding="utf-8")
    wt_mgr.commit_changes(t1.path, "add good.py")

    t2 = wt_mgr.create_worktree(repo, "bad-2", base_branch="frontman/integration")
    (t2.path / "broken_flag.txt").write_text("trigger fail\n", encoding="utf-8")
    wt_mgr.commit_changes(t2.path, "add broken_flag.txt")

    verifier = VerificationRunner(
        command_runner=_SelectiveRunner(fail_if_contains="broken_flag.txt")  # type: ignore[arg-type]
    )
    coord = IntegrationCoordinator(worktree_mgr=wt_mgr, verifier=verifier)

    res1, res2 = await asyncio.gather(
        coord.integrate_task_branch_async(repo, "ok-1"),
        coord.integrate_task_branch_async(repo, "bad-2"),
    )

    assert res1.merged is True
    assert res1.verification_passed is True
    assert res2.merged is False
    assert res2.verification_passed is False
    # Failed post-merge check rolled back _integration and preserved bad-2 worktree
    integ_wt = (repo / ".worktrees" / "_integration").resolve()
    assert not (integ_wt / "broken_flag.txt").exists()
    assert (integ_wt / "good.py").exists()
    assert t2.path.exists()


@pytest.mark.asyncio
async def test_post_merge_security_review_rollback(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)
    wt_mgr = GitWorktreeManager()
    wt_mgr.ensure_integration_branch(repo)

    t_sec = wt_mgr.create_worktree(repo, "sec-1", base_branch="frontman/integration")
    (t_sec.path / "unsafe.py").write_text(
        "import subprocess\nsubprocess.run('echo hi', shell=True)\n",
        encoding="utf-8",
    )
    wt_mgr.commit_changes(t_sec.path, "add unsafe.py")

    audit = SecurityAuditService()
    sec_reviewer = SecurityReviewerAgent(audit_service=audit)
    coord = IntegrationCoordinator(
        worktree_mgr=wt_mgr,
        verifier=VerificationRunner(command_runner=_SelectiveRunner()),  # type: ignore[arg-type]
        security_reviewer=sec_reviewer,
    )

    res = await coord.integrate_task_branch_async(
        repo,
        "sec-1",
        changed_files=["unsafe.py"],
        project_id=uuid4(),
    )
    assert res.merged is False
    assert res.security_passed is False
    assert res.high_risk_detected is True
    integ_wt = (repo / ".worktrees" / "_integration").resolve()
    assert not (integ_wt / "unsafe.py").exists()
    assert t_sec.path.exists()


def test_deliver_to_main_enforces_approval_gate_and_cleans_worktrees(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)

    wt_mgr = GitWorktreeManager()
    wt_mgr.ensure_integration_branch(repo)

    t1 = wt_mgr.create_worktree(repo, "clean-1", base_branch="frontman/integration")
    (t1.path / "feature.py").write_text("value = 42\n", encoding="utf-8")
    wt_mgr.commit_changes(t1.path, "add feature")

    t_dirty = wt_mgr.create_worktree(repo, "dirty-2", base_branch="frontman/integration")
    (t_dirty.path / "wip.txt").write_text("uncommitted\n", encoding="utf-8")

    approvals = ApprovalManager()
    coord = IntegrationCoordinator(
        worktree_mgr=wt_mgr,
        verifier=VerificationRunner(command_runner=_SelectiveRunner()),  # type: ignore[arg-type]
        approval_manager=approvals,
    )
    res_merge = coord.integrate_task_branch(repo, "clean-1")
    assert res_merge.merged is True

    project_id = uuid4()
    wrong_gate = approvals.request_gate(project_id=project_id, gate_type=GateType.TASK_PLAN)
    approvals.resolve_gate(gate_id=wrong_gate.id, approved=True)

    denied_mismatch = coord.deliver_to_main(
        repo,
        delivery_approved=True,
        gate_id=wrong_gate.id,
    )
    assert denied_mismatch.merged is False
    assert "expected gate type" in denied_mismatch.message.lower()

    delivery_gate = approvals.request_gate(project_id=project_id, gate_type=GateType.FINAL_DELIVERY)
    denied_pending = coord.deliver_to_main(
        repo,
        delivery_approved=True,
        gate_id=delivery_gate.id,
    )
    assert denied_pending.merged is False
    assert "not approved" in denied_pending.message.lower()

    approvals.resolve_gate(gate_id=delivery_gate.id, approved=True)
    delivered = coord.deliver_to_main(
        repo,
        delivery_approved=True,
        gate_id=delivery_gate.id,
    )
    assert delivered.merged is True
    assert (repo / "feature.py").is_file()

    removed = coord.cleanup_merged_worktrees(repo)
    assert "frontman/task-clean-1" in removed
    assert not t1.path.exists()
    assert t_dirty.path.exists()
