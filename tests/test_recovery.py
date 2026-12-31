import subprocess
import uuid
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from sqlalchemy.orm import Session

from frontman.core.errors import RecoveryError
from frontman.db.models import Project, Task, WorkflowCheckpoint, WorkflowRun
from frontman.db.repositories import (
    ExecutionLogRepository,
    ProjectRepository,
    TaskRepository,
    WorkflowCheckpointRepository,
    WorkflowRunRepository,
)
from frontman.orchestrator.recovery import RecoveryManager
from frontman.orchestrator.state import (
    WorkflowStage,
    WorkflowState,
    compute_checkpoint_checksum,
)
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


class _RecoveryHarness:
    def __init__(self, project_id: uuid.UUID, repo_root: Path) -> None:
        self.project = Project(
            id=project_id,
            name="rec-demo",
            repo_path=str(repo_root),
            lifecycle_stage=WorkflowStage.IMPLEMENT.value,
        )
        self.run = WorkflowRun(
            id=uuid.uuid4(),
            project_id=project_id,
            raw_idea="Build service",
            current_stage=WorkflowStage.IMPLEMENT.value,
            status="running",
        )
        state = WorkflowState(
            project_id=project_id,
            run_id=self.run.id,
            raw_idea="Build service",
            stage=WorkflowStage.IMPLEMENT,
        )
        payload = state.to_checkpoint_payload()
        self.checkpoint = WorkflowCheckpoint(
            id=uuid.uuid4(),
            run_id=self.run.id,
            project_id=project_id,
            step_index=1,
            stage=WorkflowStage.IMPLEMENT.value,
            state_payload=payload,
            checksum=compute_checkpoint_checksum(payload),
        )
        self.tasks: list[Task] = []
        self.logs: list[dict[str, object]] = []
        self.session = MagicMock(spec=Session)

        self.project_repo = MagicMock(spec=ProjectRepository)
        self.project_repo.get.side_effect = lambda _s, pid: (
            self.project if pid == project_id else None
        )
        self.project_repo.update_stage.side_effect = self._update_project_stage

        self.task_repo = MagicMock(spec=TaskRepository)
        self.task_repo.list_for_project.side_effect = lambda _s, _pid: list(self.tasks)

        self.run_repo = MagicMock(spec=WorkflowRunRepository)
        self.run_repo.get_latest_for_project.return_value = self.run
        self.run_repo.update_state.side_effect = self._update_run_state

        self.checkpoint_repo = MagicMock(spec=WorkflowCheckpointRepository)
        self.checkpoint_repo.get_latest_for_run.return_value = self.checkpoint
        self.checkpoint_repo.get_latest_for_project.return_value = self.checkpoint

        self.log_repo = MagicMock(spec=ExecutionLogRepository)
        self.log_repo.append.side_effect = lambda _s, **kw: self.logs.append(kw)

    def _update_project_stage(self, _s: Session, _pid: uuid.UUID, stage: str) -> Project:
        self.project.lifecycle_stage = stage
        return self.project

    def _update_run_state(self, _s: Session, _rid: uuid.UUID, **kw: object) -> WorkflowRun:
        if kw.get("current_stage") is not None:
            self.run.current_stage = str(kw["current_stage"])
        if kw.get("status") is not None:
            self.run.status = str(kw["status"])
        if kw.get("last_error") is not None:
            self.run.last_error = str(kw["last_error"])
        return self.run


def test_recover_project_reconciles_stale_tasks_and_logs(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)

    wt_mgr = GitWorktreeManager()
    project_id = uuid.uuid4()
    harness = _RecoveryHarness(project_id, repo)

    t_claimed = Task(
        id=uuid.uuid4(),
        project_id=project_id,
        title="Claimed",
        description="d",
        acceptance_criteria="ac",
        status="claimed",
        claimed_by="w1",
    )
    t_dirty = Task(
        id=uuid.uuid4(),
        project_id=project_id,
        title="Dirty in progress",
        description="d",
        acceptance_criteria="ac",
        status="in_progress",
    )
    dirty_wt = wt_mgr.create_worktree(repo, str(t_dirty.id))
    (dirty_wt.path / "wip.txt").write_text("dirty", encoding="utf-8")

    t_integrating = Task(
        id=uuid.uuid4(),
        project_id=project_id,
        title="Integrating",
        description="d",
        acceptance_criteria="ac",
        status="integrating",
    )
    wt_mgr.create_worktree(repo, str(t_integrating.id))

    t_done = Task(
        id=uuid.uuid4(),
        project_id=project_id,
        title="Completed",
        description="d",
        acceptance_criteria="ac",
        status="completed",
    )
    harness.tasks = [t_claimed, t_dirty, t_integrating, t_done]

    rec = RecoveryManager(
        worktree_mgr=wt_mgr,
        project_repo=harness.project_repo,
        task_repo=harness.task_repo,
        run_repo=harness.run_repo,
        checkpoint_repo=harness.checkpoint_repo,
        log_repo=harness.log_repo,
    )
    plan = rec.recover_project(harness.session, project_id=project_id, repo_root=repo)

    assert plan.checkpoint_verified is True
    assert plan.resume_stage == WorkflowStage.DISPATCH
    assert t_claimed.status == "pending"
    assert t_claimed.claimed_by is None
    assert t_dirty.status == "blocked"
    assert t_integrating.status == "verified"
    assert t_done.status == "completed"
    assert str(t_claimed.id) in plan.reset_task_ids
    assert str(t_dirty.id) in plan.blocked_task_ids
    assert any(log["action"] == "project_recovered" for log in harness.logs)


def test_recover_project_fails_closed_on_tampered_checkpoint(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)

    project_id = uuid.uuid4()
    harness = _RecoveryHarness(project_id, repo)
    harness.checkpoint.checksum = "sha256:tampered-invalid-checksum"

    rec = RecoveryManager(
        project_repo=harness.project_repo,
        task_repo=harness.task_repo,
        run_repo=harness.run_repo,
        checkpoint_repo=harness.checkpoint_repo,
        log_repo=harness.log_repo,
    )

    with pytest.raises(RecoveryError) as exc_tamper:
        rec.recover_project(harness.session, project_id=project_id, repo_root=repo)

    assert exc_tamper.value.code == "CHECKPOINT_CHECKSUM_MISMATCH"
    assert harness.run.status == "blocked"
    assert harness.project.lifecycle_stage == "blocked"
    assert any(log["action"] == "checkpoint_integrity_failed" for log in harness.logs)


def test_recover_project_preserves_high_risk_gate_and_blocked_tasks(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)

    wt_mgr = GitWorktreeManager()
    project_id = uuid.uuid4()
    harness = _RecoveryHarness(project_id, repo)

    high_risk_state = WorkflowState(
        project_id=project_id,
        run_id=harness.run.id,
        raw_idea="Build service",
        stage=WorkflowStage.GATE_HIGH_RISK,
        high_risk_reason="Security finding",
    )
    payload = high_risk_state.to_checkpoint_payload()
    harness.checkpoint.stage = WorkflowStage.GATE_HIGH_RISK.value
    harness.checkpoint.state_payload = payload
    harness.checkpoint.checksum = compute_checkpoint_checksum(payload)

    t_blocked = Task(
        id=uuid.uuid4(),
        project_id=project_id,
        title="High risk task",
        description="d",
        acceptance_criteria="ac",
        status="blocked",
        claimed_by="stale-worker",
    )
    harness.tasks = [t_blocked]

    rec = RecoveryManager(
        worktree_mgr=wt_mgr,
        project_repo=harness.project_repo,
        task_repo=harness.task_repo,
        run_repo=harness.run_repo,
        checkpoint_repo=harness.checkpoint_repo,
        log_repo=harness.log_repo,
    )
    plan = rec.recover_project(harness.session, project_id=project_id, repo_root=repo)

    assert plan.checkpoint_verified is True
    assert plan.resume_stage == WorkflowStage.GATE_HIGH_RISK
    assert t_blocked.status == "blocked"
    assert t_blocked.claimed_by is None
    assert str(t_blocked.id) in plan.blocked_task_ids
    assert plan.reset_task_ids == []


def test_recover_project_handles_missing_or_incomplete_integration_worktree(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)

    # Create a stale .git-less _integration directory to verify repo_root is untouched
    stale_integ = repo / ".worktrees" / "_integration"
    stale_integ.mkdir(parents=True)
    (repo / "uncommitted.txt").write_text("keep me", encoding="utf-8")

    wt_mgr = GitWorktreeManager()
    project_id = uuid.uuid4()
    harness = _RecoveryHarness(project_id, repo)

    t_integ = Task(
        id=uuid.uuid4(),
        project_id=project_id,
        title="Integrating task",
        description="d",
        acceptance_criteria="ac",
        status="integrating",
    )
    wt_mgr.create_worktree(repo, str(t_integ.id))
    harness.tasks = [t_integ]

    rec = RecoveryManager(
        worktree_mgr=wt_mgr,
        project_repo=harness.project_repo,
        task_repo=harness.task_repo,
        run_repo=harness.run_repo,
        checkpoint_repo=harness.checkpoint_repo,
        log_repo=harness.log_repo,
    )
    plan = rec.recover_project(harness.session, project_id=project_id, repo_root=repo)

    assert t_integ.status == "verified"
    assert plan.resume_stage == WorkflowStage.DISPATCH
    assert (repo / "uncommitted.txt").read_text(encoding="utf-8") == "keep me"


@pytest.mark.parametrize(
    ("bad_payload", "checksum"),
    [
        ({}, compute_checkpoint_checksum({})),
        ({"stage": "init"}, compute_checkpoint_checksum({"stage": "init"})),
        (None, "sha256:irrelevant"),
        (["not", "a", "dict"], "sha256:irrelevant"),
    ],
)
def test_recover_project_fails_closed_on_empty_or_corrupt_payload(
    tmp_path: Path,
    bad_payload: object,
    checksum: str,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)

    project_id = uuid.uuid4()
    harness = _RecoveryHarness(project_id, repo)
    harness.checkpoint.state_payload = bad_payload  # type: ignore[assignment]
    harness.checkpoint.checksum = checksum

    rec = RecoveryManager(
        project_repo=harness.project_repo,
        task_repo=harness.task_repo,
        run_repo=harness.run_repo,
        checkpoint_repo=harness.checkpoint_repo,
        log_repo=harness.log_repo,
    )

    with pytest.raises(RecoveryError) as exc_corrupt:
        rec.recover_project(harness.session, project_id=project_id, repo_root=repo)

    assert exc_corrupt.value.code == "CHECKPOINT_CORRUPTED"
    assert harness.run.status == "blocked"
    assert harness.project.lifecycle_stage == "blocked"
    assert any(log["action"] == "checkpoint_payload_corrupted" for log in harness.logs)


def test_recover_project_raises_on_missing_project(tmp_path: Path) -> None:
    project_id = uuid.uuid4()
    harness = _RecoveryHarness(project_id, tmp_path)
    rec = RecoveryManager(
        project_repo=harness.project_repo,
        task_repo=harness.task_repo,
        run_repo=harness.run_repo,
        checkpoint_repo=harness.checkpoint_repo,
        log_repo=harness.log_repo,
    )

    with pytest.raises(RecoveryError) as exc_missing:
        rec.recover_project(harness.session, project_id=uuid.uuid4(), repo_root=tmp_path)

    assert exc_missing.value.code == "PROJECT_NOT_FOUND"
