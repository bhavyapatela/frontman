import json
import subprocess
import uuid
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import SecretStr

from frontman.agents.contracts import ArtifactType
from frontman.core.config import Settings
from frontman.core.errors import DatabaseError, WorkflowError
from frontman.db.models import ApprovalGate, Task, WorkflowRun
from frontman.db.session import session_scope
from frontman.llm.circuit_breaker import CircuitBreaker, CircuitBreakerOpenError, CircuitState
from frontman.llm.contracts import LLMMessage, LLMRequest, LLMResponse, MessageRole
from frontman.llm.errors import LLMServerError
from frontman.llm.groq_adapter import GroqAdapter
from frontman.orchestrator import (
    ArtifactDetail,
    ArtifactService,
    CheckpointSummary,
    FactoryOrchestrator,
    OverviewActiveRun,
    OverviewSummary,
    OverviewTotals,
    TaskDiffSummary,
    VerificationEvidenceSummary,
    WorkflowStage,
)
from frontman.verification.runner import (
    CheckResult,
    VerificationDecision,
    VerificationReport,
    VerificationRunner,
    persist_evidence,
)
from frontman.workspace.runner import CommandResult
from frontman.workspace.worktree import GitWorktreeManager, WorktreeError
from tests.test_factory_e2e import _InMemoryStore


class _PassRunner:
    def run(self, command: list[str], *, cwd: Path, **_: object) -> CommandResult:
        _ = cwd
        return CommandResult(command=command, returncode=0, stdout="ok", stderr="")


def _init_repo(repo: Path) -> None:
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "test@example.com"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Test User"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    (repo / "README.md").write_text("# Demo\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)


def test_orchestrator_exports_new_read_models() -> None:
    assert ArtifactDetail.__name__ == "ArtifactDetail"
    assert CheckpointSummary.__name__ == "CheckpointSummary"
    assert VerificationEvidenceSummary.__name__ == "VerificationEvidenceSummary"
    assert TaskDiffSummary.__name__ == "TaskDiffSummary"
    assert OverviewActiveRun.__name__ == "OverviewActiveRun"
    assert OverviewTotals.__name__ == "OverviewTotals"
    assert OverviewSummary.__name__ == "OverviewSummary"


@pytest.mark.asyncio
async def test_factory_wires_circuit_breaker_at_single_layer_and_recovers(tmp_path: Path) -> None:
    store = _InMemoryStore()
    settings = Settings(
        groq_api_key=SecretStr("gsk_test_not_real"),
        database_url=SecretStr("postgresql+psycopg://user:pass@localhost:5432/frontman"),
        use_mock_llm=False,
    )
    now_value = [100.0]
    breaker = CircuitBreaker(
        failure_threshold=2,
        recovery_timeout_seconds=10.0,
        clock=lambda: now_value[0],
        provider_name="groq",
    )

    live_factory = FactoryOrchestrator(
        settings=settings,
        session_factory=store.session_factory(),
        circuit_breaker=breaker,
        record_token_usage=False,
    )
    assert isinstance(live_factory._llm_provider, GroqAdapter)
    assert live_factory._llm_provider._circuit_breaker is None
    assert live_factory._budgeted_client._circuit_breaker is breaker
    assert live_factory.circuit_breaker_status()["state"] == CircuitState.CLOSED.value

    class _FlakyProvider:
        provider_name = "flaky"

        def __init__(self) -> None:
            self.fail = True

        async def complete(self, request: LLMRequest) -> LLMResponse:
            _ = request
            if self.fail:
                raise LLMServerError("upstream 503", provider="flaky")
            return LLMResponse(content="{}", provider="flaky", model="llama-3.3-70b-versatile")

    flaky = _FlakyProvider()
    test_breaker = CircuitBreaker(
        failure_threshold=2,
        recovery_timeout_seconds=10.0,
        clock=lambda: now_value[0],
        provider_name="flaky",
    )
    factory = FactoryOrchestrator.for_testing(
        session_factory=store.session_factory(),
        llm_provider=flaky,  # type: ignore[arg-type]
        circuit_breaker=test_breaker,
        use_budget_store=False,
        record_token_usage=False,
    )
    proj = factory.create_project("cb-demo", tmp_path)

    req = LLMRequest(
        messages=[LLMMessage(role=MessageRole.USER, content="ping")],
        max_tokens=32,
        agent_role="planner",
    )
    with pytest.raises(LLMServerError):
        await factory._budgeted_client.complete(req, project_id=proj.id)
    assert factory.circuit_breaker_status()["failure_count"] == 1
    assert factory.circuit_breaker_status()["state"] == CircuitState.CLOSED.value

    with pytest.raises(LLMServerError):
        await factory._budgeted_client.complete(req, project_id=proj.id)
    assert factory.circuit_breaker_status()["state"] == CircuitState.OPEN.value

    with pytest.raises(CircuitBreakerOpenError):
        await factory._budgeted_client.complete(req, project_id=proj.id)

    # Advance clock past recovery timeout -> HALF_OPEN probe succeeds -> CLOSED
    now_value[0] += 15.0
    assert factory.circuit_breaker_status()["state"] == CircuitState.HALF_OPEN.value
    flaky.fail = False
    res = await factory._budgeted_client.complete(req, project_id=proj.id)
    assert res.provider == "flaky"
    assert factory.circuit_breaker_status()["state"] == CircuitState.CLOSED.value
    assert factory.circuit_breaker_status()["failure_count"] == 0

    disabled_factory = FactoryOrchestrator.for_testing(
        session_factory=store.session_factory(),
        use_budget_store=False,
    )
    assert disabled_factory.circuit_breaker_status()["enabled"] is False
    assert disabled_factory.circuit_breaker_status()["state"] == "disabled"


@pytest.mark.asyncio
async def test_get_artifact_and_list_checkpoints(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)

    store = _InMemoryStore()
    factory = FactoryOrchestrator.for_testing(
        session_factory=store.session_factory(),
        use_budget_store=False,
    )
    p1 = factory.create_project("proj-1", repo)
    p2 = factory.create_project("proj-2", repo)

    progress = await factory.submit_idea(p1.id, "Build artifact read model")
    assert progress.run_id is not None

    arts = factory.list_artifacts(p1.id)
    assert len(arts) >= 2
    detail = factory.get_artifact(p1.id, arts[0].id, verify_checksum=True)
    assert isinstance(detail, ArtifactDetail)
    assert detail.integrity_valid is True
    assert len(detail.content) > 0

    unverified = factory.get_artifact(p1.id, arts[0].id, verify_checksum=False)
    assert unverified.integrity_valid is None

    # Wrong project raises ARTIFACT_NOT_FOUND
    with pytest.raises(DatabaseError) as exc_wrong_proj:
        factory.get_artifact(p2.id, arts[0].id)
    assert exc_wrong_proj.value.code == "ARTIFACT_NOT_FOUND"

    # Missing artifact raises ARTIFACT_NOT_FOUND
    with pytest.raises(DatabaseError) as exc_missing:
        factory.get_artifact(p1.id, uuid.uuid4())
    assert exc_missing.value.code == "ARTIFACT_NOT_FOUND"

    # Tampered artifact reports integrity_valid=False
    store.artifacts[arts[0].id].content = "tampered content"
    tampered = factory.get_artifact(p1.id, arts[0].id, verify_checksum=True)
    assert tampered.integrity_valid is False

    checkpoints = factory.list_checkpoints(p1.id)
    assert len(checkpoints) >= 1
    assert all(isinstance(cp, CheckpointSummary) for cp in checkpoints)
    assert [cp.step_index for cp in checkpoints] == sorted(cp.step_index for cp in checkpoints)

    limited = factory.list_checkpoints(p1.id, run_id=progress.run_id, limit=1)
    assert len(limited) == 1

    assert factory.list_checkpoints(p2.id) == []
    with pytest.raises(ValueError):
        factory.list_checkpoints(p1.id, limit=0)


def test_list_verification_evidence_parses_both_shapes_and_malformed_json(tmp_path: Path) -> None:
    store = _InMemoryStore()
    factory = FactoryOrchestrator.for_testing(
        session_factory=store.session_factory(),
        use_budget_store=False,
    )
    proj = factory.create_project("verify-demo", tmp_path)
    art_service = ArtifactService()

    report = VerificationReport(
        decision=VerificationDecision.PASS,
        checks=[CheckResult(name="pytest", status="passed", returncode=0, output="2 passed")],
        missing_capabilities=["missing_linter"],
        evidence_summary="pytest=passed; ruff=missing",
        evidence_checksum="sha256:abc",
        evidence_payload={"decision": "PASS"},
    )
    scheduler_payload = {
        "task_id": str(uuid.uuid4()),
        "decision": "FAIL",
        "failed_checks": ["mypy"],
        "findings": [{"severity": "error", "message": "mypy: failed (type error)"}],
        "evidence_refs": [
            {
                "artifact_id": str(uuid.uuid4()),
                "artifact_type": "verification_evidence",
                "version": 1,
                "checksum": "sha256:def",
                "summary": "mypy=failed",
            }
        ],
    }

    with session_scope(store.session_factory()) as session:
        persist_evidence(session, proj.id, art_service, report)
        art_service.create_artifact(
            session,
            project_id=proj.id,
            artifact_type=ArtifactType.VERIFICATION_EVIDENCE,
            content=json.dumps(scheduler_payload),
        )
        art_service.create_artifact(
            session,
            project_id=proj.id,
            artifact_type=ArtifactType.VERIFICATION_EVIDENCE,
            content="{not-valid-json",
        )

    evidence = factory.list_verification_evidence(proj.id)
    assert len(evidence) == 3

    ev_runner = evidence[0]
    assert ev_runner.decision == "PASS"
    assert ev_runner.summary == "pytest=passed; ruff=missing"
    assert ev_runner.checks == [
        {
            "name": "pytest",
            "status": "passed",
            "returncode": 0,
            "output": "2 passed",
            "command": [],
        }
    ]
    assert ev_runner.missing_capabilities == ["missing_linter"]
    assert ev_runner.integrity_valid is True

    ev_scheduler = evidence[1]
    assert ev_scheduler.decision == "FAIL"
    assert ev_scheduler.summary == "mypy=failed"
    assert ev_scheduler.checks[0]["name"] == "mypy"
    assert ev_scheduler.integrity_valid is True

    ev_bad = evidence[2]
    assert ev_bad.decision == "UNKNOWN"
    assert "Malformed" in ev_bad.summary
    assert ev_bad.integrity_valid is True


@pytest.mark.asyncio
async def test_get_task_diff_committed_uncommitted_and_error_cases(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)
    (repo / "tests").mkdir()
    (repo / "src").mkdir()
    (repo / "pyproject.toml").write_text("[tool.ruff]\n[tool.mypy]\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "setup"], cwd=repo, check=True, capture_output=True)

    store = _InMemoryStore()
    wt_mgr = GitWorktreeManager()
    wt_mgr.ensure_integration_branch(repo)

    factory = FactoryOrchestrator.for_testing(
        session_factory=store.session_factory(),
        worktree_manager=wt_mgr,
        use_budget_store=False,
    )
    p1 = factory.create_project("diff-proj", repo)
    p2 = factory.create_project("other-proj", repo)

    with session_scope(store.session_factory()) as session:
        t1 = Task(
            project_id=p1.id,
            title="Diff task",
            description="Write files",
            acceptance_criteria="Files exist",
            status="in_progress",
        )
        session.add(t1)
        t_missing_wt = Task(
            project_id=p1.id,
            title="No worktree task",
            description="Never created",
            acceptance_criteria="None",
            status="pending",
        )
        session.add(t_missing_wt)

    wt_info = wt_mgr.create_worktree(repo, str(t1.id), base_branch="frontman/integration")
    (wt_info.path / "src").mkdir(parents=True, exist_ok=True)
    (wt_info.path / "src" / "feature.py").write_text("VALUE = 42\n", encoding="utf-8")
    wt_mgr.commit_changes(wt_info.path, "feat: add feature")
    # Also add an uncommitted untracked file
    (wt_info.path / "src" / "wip.py").write_text("WIP = True\n", encoding="utf-8")

    diff = factory.get_task_diff(p1.id, t1.id)
    assert isinstance(diff, TaskDiffSummary)
    assert diff.task_id == t1.id
    assert diff.project_id == p1.id
    assert diff.branch_name == wt_info.branch_name
    assert "src/feature.py" in diff.changed_files
    assert "src/wip.py" in diff.changed_files
    assert "VALUE = 42" in diff.patch
    assert diff.truncated is False

    # Wrong project -> TASK_NOT_FOUND
    with pytest.raises(DatabaseError) as exc_wrong_proj:
        factory.get_task_diff(p2.id, t1.id)
    assert exc_wrong_proj.value.code == "TASK_NOT_FOUND"

    # Missing worktree -> TASK_WORKTREE_NOT_FOUND (maps to 404 in API)
    with pytest.raises(WorkflowError) as exc_no_wt:
        factory.get_task_diff(p1.id, t_missing_wt.id)
    assert exc_no_wt.value.code == "TASK_WORKTREE_NOT_FOUND"

    # Delegated get_worktree_diff path + WorktreeError wrapping
    class _DelegatingWorktreeMgr(GitWorktreeManager):
        def get_worktree_diff(
            self, repo_root: Path, task_id: str, *, base_branch: str = "frontman/integration"
        ) -> object:
            _ = (repo_root, base_branch)
            if task_id == str(t_missing_wt.id):
                raise WorktreeError("worktree missing")
            return type(
                "_WT",
                (),
                {
                    "branch_name": f"frontman/task-{task_id}",
                    "worktree_path": wt_info.path,
                    "base_branch": base_branch,
                    "changed_files": ["src/feature.py"],
                    "diff_stat": "1 file changed",
                    "patch": "x" * 20_000,
                    "truncated": True,
                },
            )()

    delegating_factory = FactoryOrchestrator.for_testing(
        session_factory=store.session_factory(),
        worktree_manager=_DelegatingWorktreeMgr(),
        use_budget_store=False,
    )
    delegated_diff = delegating_factory.get_task_diff(p1.id, t1.id)
    assert delegated_diff.truncated is True
    assert delegated_diff.diff_stat == "1 file changed"
    with pytest.raises(WorkflowError) as exc_delegated_missing:
        delegating_factory.get_task_diff(p1.id, t_missing_wt.id)
    assert exc_delegated_missing.value.code == "TASK_WORKTREE_NOT_FOUND"


def test_get_overview_batched_aggregation(tmp_path: Path) -> None:
    store = _InMemoryStore()
    factory = FactoryOrchestrator.for_testing(
        session_factory=store.session_factory(),
        verification_runner=VerificationRunner(command_runner=_PassRunner()),  # type: ignore[arg-type]
        use_budget_store=False,
    )

    empty_overview = factory.get_overview()
    assert empty_overview.totals == OverviewTotals(
        projects=0,
        active_projects=0,
        running_workflows=0,
        pending_approvals=0,
        completed_tasks=0,
        failed_tasks=0,
        total_tokens=0,
    )
    assert empty_overview.active_runs == []

    p1 = factory.create_project("proj-active", tmp_path / "r1")
    p2 = factory.create_project("proj-waiting", tmp_path / "r2")

    with session_scope(store.session_factory()) as session:
        session.add(
            WorkflowRun(
                project_id=p1.id,
                raw_idea="Run 1",
                current_stage=WorkflowStage.DISPATCH.value,
                status="running",
            )
        )
        session.add(
            WorkflowRun(
                project_id=p2.id,
                raw_idea="Run 2",
                current_stage=WorkflowStage.GATE_SPEC_ARCH.value,
                status="waiting_approval",
            )
        )
        session.add(
            Task(
                project_id=p1.id,
                title="Done",
                description="d",
                acceptance_criteria="ac",
                status="completed",
            )
        )
        session.add(
            Task(
                project_id=p2.id,
                title="Fail",
                description="d",
                acceptance_criteria="ac",
                status="failed",
            )
        )
        session.add(ApprovalGate(project_id=p2.id, gate_type="spec_arch", status="pending"))
        session.add(ApprovalGate(project_id=p1.id, gate_type="spec_arch", status="approved"))

    factory._record_token_usage(
        project_id=p1.id,
        task_id=None,
        agent_role="planner",
        provider="mock",
        model="deterministic",
        prompt_tokens=30,
        completion_tokens=20,
        cost_usd=Decimal("0.000500"),
        status="succeeded",
    )

    overview = factory.get_overview()
    assert overview.totals.projects == 2
    assert overview.totals.active_projects == 1
    assert overview.totals.running_workflows == 1
    assert overview.totals.pending_approvals == 1
    assert overview.totals.completed_tasks == 1
    assert overview.totals.failed_tasks == 1
    assert overview.totals.total_tokens == 50
    assert overview.estimated_cost_usd == Decimal("0.000500")
    assert len(overview.active_runs) == 1
    assert overview.active_runs[0].project.id == p1.id
    assert overview.active_runs[0].stage == WorkflowStage.DISPATCH.value
    assert len(overview.projects) == 2
