from contextlib import contextmanager
from typing import Any
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import pytest
from sqlalchemy.orm import Session, sessionmaker

from frontman.agents.architect import ArchitectAgent
from frontman.agents.contracts import ArtifactType
from frontman.agents.planner import PlannerAgent
from frontman.agents.task_planner import TaskDraft, TaskPlannerAgent, _TaskPlanPayload
from frontman.core.errors import WorkflowError
from frontman.db.models import (
    ApprovalGate,
    Artifact,
    Project,
    Task,
    WorkflowCheckpoint,
    WorkflowRun,
)
from frontman.db.repositories import (
    ArtifactRepository,
    ExecutionLogRepository,
    ProjectRepository,
    TaskRepository,
    WorkflowCheckpointRepository,
    WorkflowRunRepository,
)
from frontman.llm.mock_provider import DeterministicMockProvider
from frontman.orchestrator.approvals import ApprovalManager
from frontman.orchestrator.artifacts import ArtifactService
from frontman.orchestrator.graph import (
    LANGGRAPH_AVAILABLE,
    TRANSITION_TABLE,
    FrontmanStateGraph,
    route_next_stage,
    validate_transition,
)
from frontman.orchestrator.state import (
    WorkflowStage,
    WorkflowState,
    compute_checkpoint_checksum,
)
from frontman.orchestrator.workflow import FrontmanWorkflow
from frontman.security.audit import SecurityAuditService


def test_transition_table_completeness_and_validation() -> None:
    assert set(TRANSITION_TABLE.keys()) == set(WorkflowStage)
    assert validate_transition(WorkflowStage.INIT, WorkflowStage.PLANNING) is True
    assert validate_transition(WorkflowStage.PLANNING, WorkflowStage.GATE_SPEC_ARCH) is True
    assert validate_transition(WorkflowStage.INIT, WorkflowStage.DELIVERED) is False
    assert TRANSITION_TABLE[WorkflowStage.DELIVERED] == ()
    assert TRANSITION_TABLE[WorkflowStage.FAILED] == ()
    assert TRANSITION_TABLE[WorkflowStage.BLOCKED] == ()


def test_route_next_stage_parity_rules() -> None:
    project_id = uuid4()

    assert route_next_stage(WorkflowState(project_id=project_id)) == WorkflowStage.PLANNING
    assert (
        route_next_stage(WorkflowState(project_id=project_id, stage=WorkflowStage.PLANNING))
        == WorkflowStage.GATE_SPEC_ARCH
    )

    gate_paused = WorkflowState(
        project_id=project_id,
        stage=WorkflowStage.GATE_SPEC_ARCH,
        pending_gate_id=uuid4(),
    )
    assert route_next_stage(gate_paused) == WorkflowStage.GATE_SPEC_ARCH

    gate_cleared = WorkflowState(project_id=project_id, stage=WorkflowStage.GATE_SPEC_ARCH)
    assert route_next_stage(gate_cleared) == WorkflowStage.TASK_PLANNING

    risk_state = WorkflowState(
        project_id=project_id,
        stage=WorkflowStage.IMPLEMENT,
        high_risk_reason="shell policy violation",
        high_risk_approved=False,
    )
    assert route_next_stage(risk_state) == WorkflowStage.GATE_HIGH_RISK

    risk_approved = WorkflowState(
        project_id=project_id,
        stage=WorkflowStage.IMPLEMENT,
        high_risk_reason="shell policy violation",
        high_risk_approved=True,
    )
    assert route_next_stage(risk_approved) == WorkflowStage.VERIFY

    exhausted = WorkflowState(
        project_id=project_id,
        stage=WorkflowStage.PLANNING,
        iteration_count=10,
        max_iterations=10,
    )
    assert route_next_stage(exhausted) == WorkflowStage.FAILED


@pytest.mark.asyncio
async def test_state_graph_fallback_and_backend_parity() -> None:
    graph = FrontmanStateGraph(prefer_langgraph=False)
    assert graph.backend_name == "local_fallback"

    def _plan(state: WorkflowState) -> WorkflowState:
        state.stage = WorkflowStage.GATE_SPEC_ARCH
        state.pending_gate_id = uuid4()
        return state

    graph.register_node(WorkflowStage.PLANNING, _plan)
    result = await graph.run(WorkflowState(project_id=uuid4()))
    assert result.stage == WorkflowStage.GATE_SPEC_ARCH
    assert result.pending_gate_id is not None

    if LANGGRAPH_AVAILABLE:
        lg_graph = FrontmanStateGraph(prefer_langgraph=True)
        assert lg_graph.backend_name == "langgraph"
        lg_graph.register_node(WorkflowStage.PLANNING, _plan)
        lg_result = await lg_graph.run(WorkflowState(project_id=result.project_id))
        assert lg_result.stage == result.stage
        assert lg_result.pending_gate_id is not None

    # Illegal custom node transition fails closed
    bad_graph = FrontmanStateGraph(prefer_langgraph=False)

    def _illegal(state: WorkflowState) -> WorkflowState:
        state.stage = WorkflowStage.DELIVERED
        return state

    bad_graph.register_node(WorkflowStage.PLANNING, _illegal)
    with pytest.raises(WorkflowError) as exc_illegal:
        await bad_graph.run(WorkflowState(project_id=uuid4(), stage=WorkflowStage.PLANNING))
    assert exc_illegal.value.code == "ILLEGAL_WORKFLOW_TRANSITION"


@pytest.mark.asyncio
async def test_state_graph_step_and_checkpoint_hook() -> None:
    recorded: list[tuple[int, WorkflowStage, WorkflowStage]] = []

    def _on_checkpoint(
        step_index: int,
        executed_stage: WorkflowStage,
        state: WorkflowState,
    ) -> None:
        recorded.append((step_index, executed_stage, state.stage))

    graph = FrontmanStateGraph(on_checkpoint=_on_checkpoint, prefer_langgraph=False)
    state = WorkflowState(project_id=uuid4(), raw_idea="Build CLI")

    step1 = await graph.step(state, step_index=0)
    assert step1.stage == WorkflowStage.PLANNING
    assert recorded == [(0, WorkflowStage.INIT, WorkflowStage.PLANNING)]

    # Checkpoint payload roundtrip & checksum determinism
    payload = step1.to_checkpoint_payload()
    checksum1 = compute_checkpoint_checksum(payload)
    checksum2 = compute_checkpoint_checksum(payload)
    assert checksum1.startswith("sha256:")
    assert checksum1 == checksum2
    restored = WorkflowState.from_checkpoint_payload(payload)
    assert restored == step1


def test_high_risk_escalation_resume_without_loop_and_rejection_block() -> None:
    llm = DeterministicMockProvider()
    audit = SecurityAuditService()
    wf = FrontmanWorkflow(
        planner=PlannerAgent(llm),
        architect=ArchitectAgent(llm),
        task_planner=TaskPlannerAgent(llm),
        audit_service=audit,
    )

    state = WorkflowState(project_id=uuid4(), stage=WorkflowStage.IMPLEMENT)
    escalated = wf.escalate_high_risk(
        state,
        reason="Requires alembic migration approval",
        resume_stage=WorkflowStage.VERIFY,
    )
    assert escalated.stage == WorkflowStage.GATE_HIGH_RISK
    assert escalated.resume_stage == WorkflowStage.VERIFY
    assert escalated.high_risk_approved is False
    assert escalated.pending_gate_id is not None
    assert len(audit.events) >= 1

    resumed = wf.apply_gate_decision(escalated, approved=True, feedback="Approved by reviewer")
    assert resumed.stage == WorkflowStage.VERIFY
    assert resumed.high_risk_approved is True
    assert resumed.resume_stage is None
    assert resumed.pending_gate_id is None

    # Re-entering escalate_high_risk consumes the one-shot approval instead of looping
    after_resume = wf.escalate_high_risk(
        resumed,
        reason="Requires alembic migration approval",
        resume_stage=WorkflowStage.VERIFY,
    )
    assert after_resume.stage == WorkflowStage.VERIFY
    assert after_resume.high_risk_approved is False

    # Rejecting GATE_HIGH_RISK transitions to BLOCKED
    escalated_again = wf.escalate_high_risk(
        WorkflowState(project_id=state.project_id, stage=WorkflowStage.IMPLEMENT),
        reason="Unsafe network tool",
    )
    blocked = wf.apply_gate_decision(
        escalated_again,
        approved=False,
        feedback="Denied by security policy",
    )
    assert blocked.stage == WorkflowStage.BLOCKED
    assert blocked.last_error == "Denied by security policy"


def test_rejection_loop_enforces_max_iterations_fail_closed() -> None:
    llm = DeterministicMockProvider()
    wf = FrontmanWorkflow(
        planner=PlannerAgent(llm),
        architect=ArchitectAgent(llm),
        task_planner=TaskPlannerAgent(llm),
    )

    state = WorkflowState(
        project_id=uuid4(),
        stage=WorkflowStage.GATE_SPEC_ARCH,
        iteration_count=1,
        max_iterations=3,
    )
    state = wf.apply_gate_decision(state, approved=False, feedback="Missing auth")
    assert state.iteration_count == 2
    assert state.stage == WorkflowStage.PLANNING

    state.stage = WorkflowStage.GATE_SPEC_ARCH
    state = wf.apply_gate_decision(state, approved=False, feedback="Still incomplete")
    assert state.iteration_count == 3
    assert state.stage == WorkflowStage.FAILED
    assert state.last_error is not None
    assert "Maximum workflow iterations" in state.last_error


class _InMemoryDBHarness:
    def __init__(self, project_id: UUID) -> None:
        self.project = Project(id=project_id, name="demo", repo_path="/tmp/demo")
        self.artifacts: dict[UUID, Artifact] = {}
        self.gates: dict[UUID, ApprovalGate] = {}
        self.tasks: dict[UUID, Task] = {}
        self.task_deps: list[tuple[UUID, UUID]] = []
        self.runs: dict[UUID, WorkflowRun] = {}
        self.checkpoints: list[WorkflowCheckpoint] = []
        self.logs: list[dict[str, Any]] = []

        self.session = MagicMock(spec=Session)
        self.session.add.side_effect = self._session_add
        self.session.get.side_effect = self._session_get

        self.project_repo = MagicMock(spec=ProjectRepository)
        self.project_repo.get.side_effect = lambda _s, pid: (
            self.project if pid == self.project.id else None
        )
        self.project_repo.update_stage.side_effect = self._update_project_stage

        self.artifact_repo = MagicMock(spec=ArtifactRepository)
        self.artifact_repo.get_next_version.side_effect = self._next_artifact_version
        self.artifact_repo.create.side_effect = self._create_artifact
        self.artifact_repo.get.side_effect = lambda _s, aid: self.artifacts.get(aid)
        self.artifact_repo.get_latest.side_effect = self._get_latest_artifact
        self.artifact_repo.mark_approved.side_effect = self._approve_artifact

        self.task_repo = MagicMock(spec=TaskRepository)
        self.task_repo.create.side_effect = self._create_task
        self.task_repo.add_dependency.side_effect = self._add_dep

        self.run_repo = MagicMock(spec=WorkflowRunRepository)
        self.run_repo.create.side_effect = self._create_run
        self.run_repo.update_state.side_effect = self._update_run

        self.checkpoint_repo = MagicMock(spec=WorkflowCheckpointRepository)
        self.checkpoint_repo.get_next_step_index.side_effect = lambda _s, rid: sum(
            1 for cp in self.checkpoints if cp.run_id == rid
        )
        self.checkpoint_repo.create.side_effect = self._create_checkpoint

        self.log_repo = MagicMock(spec=ExecutionLogRepository)
        self.log_repo.append.side_effect = lambda _s, **kw: self.logs.append(kw)

    def _session_add(self, obj: object) -> None:
        if isinstance(obj, ApprovalGate):
            if obj.id is None:
                obj.id = uuid4()
            self.gates[obj.id] = obj

    def _session_get(self, model: object, obj_id: UUID) -> object | None:
        if model is ApprovalGate:
            return self.gates.get(obj_id)
        return None

    def _update_project_stage(self, _s: Session, _pid: UUID, stage: str) -> Project:
        self.project.lifecycle_stage = stage
        return self.project

    def _next_artifact_version(self, _s: Session, pid: UUID, atype: str) -> int:
        versions = [
            a.version for a in self.artifacts.values() if a.project_id == pid and a.type == atype
        ]
        return max(versions, default=0) + 1

    def _create_artifact(
        self,
        _s: Session,
        project_id: UUID,
        artifact_type: str,
        version: int,
        content: str,
        checksum: str,
        is_approved: bool = False,
    ) -> Artifact:
        art = Artifact(
            id=uuid4(),
            project_id=project_id,
            type=artifact_type,
            version=version,
            content=content,
            checksum=checksum,
            is_approved=is_approved,
        )
        self.artifacts[art.id] = art
        return art

    def _get_latest_artifact(self, _s: Session, pid: UUID, atype: str) -> Artifact | None:
        matches = [a for a in self.artifacts.values() if a.project_id == pid and a.type == atype]
        return max(matches, key=lambda a: a.version) if matches else None

    def _approve_artifact(self, _s: Session, aid: UUID, *, approved: bool = True) -> Artifact:
        art = self.artifacts[aid]
        art.is_approved = approved
        return art

    def _create_task(
        self,
        _s: Session,
        project_id: UUID,
        title: str,
        description: str,
        acceptance_criteria: str,
    ) -> Task:
        task = Task(
            id=uuid4(),
            project_id=project_id,
            title=title,
            description=description,
            acceptance_criteria=acceptance_criteria,
        )
        self.tasks[task.id] = task
        return task

    def _add_dep(self, _s: Session, task_id: UUID, dep_id: UUID) -> None:
        self.task_deps.append((task_id, dep_id))

    def _create_run(
        self,
        _s: Session,
        project_id: UUID,
        raw_idea: str,
        *,
        current_stage: str = "init",
        status: str = "running",
        pending_gate_id: UUID | None = None,
    ) -> WorkflowRun:
        run = WorkflowRun(
            id=uuid4(),
            project_id=project_id,
            raw_idea=raw_idea,
            current_stage=current_stage,
            status=status,
            pending_gate_id=pending_gate_id,
        )
        self.runs[run.id] = run
        return run

    def _update_run(
        self,
        _s: Session,
        run_id: UUID,
        *,
        current_stage: str | None = None,
        status: str | None = None,
        pending_gate_id: UUID | None = None,
        clear_pending_gate: bool = False,
        last_error: str | None = None,
        clear_last_error: bool = False,
        completed_at: object | None = None,
    ) -> WorkflowRun:
        run = self.runs[run_id]
        if current_stage is not None:
            run.current_stage = current_stage
        if status is not None:
            run.status = status
        if clear_pending_gate:
            run.pending_gate_id = None
        elif pending_gate_id is not None:
            run.pending_gate_id = pending_gate_id
        if clear_last_error:
            run.last_error = None
        elif last_error is not None:
            run.last_error = last_error
        return run

    def _create_checkpoint(
        self,
        _s: Session,
        run_id: UUID,
        project_id: UUID,
        step_index: int,
        stage: str,
        state_payload: dict[str, Any],
        checksum: str,
    ) -> WorkflowCheckpoint:
        cp = WorkflowCheckpoint(
            id=uuid4(),
            run_id=run_id,
            project_id=project_id,
            step_index=step_index,
            stage=stage,
            state_payload=state_payload,
            checksum=checksum,
        )
        self.checkpoints.append(cp)
        return cp

    def session_factory(self) -> sessionmaker[Session]:
        harness = self

        class _Factory:
            def __call__(self) -> Session:
                return harness.session

        return _Factory()  # type: ignore[return-value]


@pytest.mark.asyncio
async def test_persisted_workflow_artifacts_gates_tasks_and_checkpoints(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_id = uuid4()
    harness = _InMemoryDBHarness(project_id)

    @contextmanager
    def _fake_scope(_sf: object) -> Any:
        yield harness.session

    monkeypatch.setattr("frontman.orchestrator.workflow.session_scope", _fake_scope)

    llm = DeterministicMockProvider()
    artifact_service = ArtifactService(repository=harness.artifact_repo)
    audit_service = SecurityAuditService()
    approval_manager = ApprovalManager(audit_service=audit_service, log_repo=harness.log_repo)

    wf = FrontmanWorkflow(
        planner=PlannerAgent(llm),
        architect=ArchitectAgent(llm),
        task_planner=TaskPlannerAgent(llm),
        session_factory=harness.session_factory(),
        artifact_service=artifact_service,
        approval_manager=approval_manager,
        audit_service=audit_service,
        graph=FrontmanStateGraph(prefer_langgraph=False),
        run_repo=harness.run_repo,
        checkpoint_repo=harness.checkpoint_repo,
        task_repo=harness.task_repo,
        project_repo=harness.project_repo,
        log_repo=harness.log_repo,
    )

    state = WorkflowState(project_id=project_id)
    state = await wf.step(state, raw_idea="Build Todo API")

    assert state.stage == WorkflowStage.GATE_SPEC_ARCH
    assert state.run_id is not None
    assert state.pending_gate_id in harness.gates
    assert harness.gates[state.pending_gate_id].gate_type == "spec_arch"
    assert ArtifactType.REQUIREMENTS.value in state.artifact_ids
    assert ArtifactType.SPEC.value in state.artifact_ids
    assert len(harness.checkpoints) >= 2
    assert all(cp.checksum.startswith("sha256:") for cp in harness.checkpoints)

    state = wf.apply_gate_decision(state, approved=True, feedback="Proceed to design")
    assert state.stage == WorkflowStage.TASK_PLANNING
    assert harness.artifacts[state.artifact_ids["requirements"]].is_approved is True
    assert harness.artifacts[state.artifact_ids["spec"]].is_approved is True

    state = await wf.step(state)
    assert state.stage == WorkflowStage.GATE_TASK_PLAN
    assert ArtifactType.ARCHITECTURE.value in state.artifact_ids
    assert ArtifactType.TASK_PLAN.value in state.artifact_ids
    assert len(state.active_task_ids) == 2
    assert len(harness.tasks) == 2
    assert len(harness.task_deps) == 1

    state = wf.apply_gate_decision(state, approved=True)
    assert state.stage == WorkflowStage.DISPATCH
    assert harness.artifacts[state.artifact_ids["architecture"]].is_approved is True
    assert harness.artifacts[state.artifact_ids["task_plan"]].is_approved is True
    assert harness.project.lifecycle_stage == "dispatch"


@pytest.mark.asyncio
async def test_task_planning_fails_closed_on_unknown_dependency(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_id = uuid4()
    harness = _InMemoryDBHarness(project_id)

    @contextmanager
    def _fake_scope(_sf: object) -> Any:
        yield harness.session

    monkeypatch.setattr("frontman.orchestrator.workflow.session_scope", _fake_scope)

    llm = DeterministicMockProvider()
    llm.enqueue_for_schema(
        "_TaskPlanPayload",
        _TaskPlanPayload(
            tasks=[
                TaskDraft(
                    key="t1",
                    title="Broken task",
                    description="Depends on missing key",
                    acceptance_criteria="Fails validation",
                    depends_on=["missing-key"],
                )
            ]
        ),
    )

    wf = FrontmanWorkflow(
        planner=PlannerAgent(llm),
        architect=ArchitectAgent(llm),
        task_planner=TaskPlannerAgent(llm),
        session_factory=harness.session_factory(),
        artifact_service=ArtifactService(repository=harness.artifact_repo),
        approval_manager=ApprovalManager(log_repo=harness.log_repo),
        run_repo=harness.run_repo,
        checkpoint_repo=harness.checkpoint_repo,
        task_repo=harness.task_repo,
        project_repo=harness.project_repo,
        log_repo=harness.log_repo,
    )

    state = WorkflowState(project_id=project_id, stage=WorkflowStage.TASK_PLANNING)
    result = await wf.step(state)
    assert result.stage == WorkflowStage.FAILED
    assert result.last_error is not None
    assert "missing-key" in result.last_error
