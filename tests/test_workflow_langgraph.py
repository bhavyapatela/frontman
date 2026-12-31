from uuid import uuid4

import pytest

from frontman.agents.architect import ArchitectAgent
from frontman.agents.planner import PlannerAgent
from frontman.agents.task_planner import TaskPlannerAgent
from frontman.core.errors import WorkflowError
from frontman.llm.mock_provider import DeterministicMockProvider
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
