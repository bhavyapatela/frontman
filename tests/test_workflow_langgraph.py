from uuid import uuid4

import pytest

from frontman.core.errors import WorkflowError
from frontman.orchestrator.graph import (
    LANGGRAPH_AVAILABLE,
    TRANSITION_TABLE,
    FrontmanStateGraph,
    route_next_stage,
    validate_transition,
)
from frontman.orchestrator.state import WorkflowStage, WorkflowState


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
