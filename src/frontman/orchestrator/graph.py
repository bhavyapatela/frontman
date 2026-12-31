from frontman.core.errors import WorkflowError
from frontman.orchestrator.state import WorkflowStage, WorkflowState

PAUSABLE_GATES: frozenset[WorkflowStage] = frozenset(
    {
        WorkflowStage.GATE_SPEC_ARCH,
        WorkflowStage.GATE_TASK_PLAN,
        WorkflowStage.GATE_HIGH_RISK,
        WorkflowStage.GATE_DELIVERY,
    }
)

TERMINAL_STAGES: frozenset[WorkflowStage] = frozenset(
    {
        WorkflowStage.DELIVERED,
        WorkflowStage.FAILED,
        WorkflowStage.BLOCKED,
    }
)

TRANSITION_TABLE: dict[WorkflowStage, tuple[WorkflowStage, ...]] = {
    WorkflowStage.INIT: (
        WorkflowStage.PLANNING,
        WorkflowStage.BLOCKED,
        WorkflowStage.FAILED,
    ),
    WorkflowStage.PLANNING: (
        WorkflowStage.GATE_SPEC_ARCH,
        WorkflowStage.BLOCKED,
        WorkflowStage.FAILED,
    ),
    WorkflowStage.GATE_SPEC_ARCH: (
        WorkflowStage.TASK_PLANNING,
        WorkflowStage.PLANNING,
        WorkflowStage.BLOCKED,
        WorkflowStage.FAILED,
    ),
    WorkflowStage.TASK_PLANNING: (
        WorkflowStage.GATE_TASK_PLAN,
        WorkflowStage.BLOCKED,
        WorkflowStage.FAILED,
    ),
    WorkflowStage.GATE_TASK_PLAN: (
        WorkflowStage.DISPATCH,
        WorkflowStage.TASK_PLANNING,
        WorkflowStage.BLOCKED,
        WorkflowStage.FAILED,
    ),
    WorkflowStage.DISPATCH: (
        WorkflowStage.IMPLEMENT,
        WorkflowStage.VERIFY,
        WorkflowStage.INTEGRATE,
        WorkflowStage.GATE_DELIVERY,
        WorkflowStage.GATE_HIGH_RISK,
        WorkflowStage.BLOCKED,
        WorkflowStage.FAILED,
    ),
    WorkflowStage.IMPLEMENT: (
        WorkflowStage.VERIFY,
        WorkflowStage.GATE_HIGH_RISK,
        WorkflowStage.BLOCKED,
        WorkflowStage.FAILED,
    ),
    WorkflowStage.GATE_HIGH_RISK: (
        WorkflowStage.DISPATCH,
        WorkflowStage.IMPLEMENT,
        WorkflowStage.VERIFY,
        WorkflowStage.INTEGRATE,
        WorkflowStage.GATE_DELIVERY,
        WorkflowStage.BLOCKED,
        WorkflowStage.FAILED,
    ),
    WorkflowStage.VERIFY: (
        WorkflowStage.INTEGRATE,
        WorkflowStage.DISPATCH,
        WorkflowStage.GATE_HIGH_RISK,
        WorkflowStage.BLOCKED,
        WorkflowStage.FAILED,
    ),
    WorkflowStage.INTEGRATE: (
        WorkflowStage.GATE_DELIVERY,
        WorkflowStage.DISPATCH,
        WorkflowStage.GATE_HIGH_RISK,
        WorkflowStage.BLOCKED,
        WorkflowStage.FAILED,
    ),
    WorkflowStage.GATE_DELIVERY: (
        WorkflowStage.DELIVERED,
        WorkflowStage.DISPATCH,
        WorkflowStage.BLOCKED,
        WorkflowStage.FAILED,
    ),
    WorkflowStage.DELIVERED: (),
    WorkflowStage.FAILED: (),
    WorkflowStage.BLOCKED: (),
}


def validate_transition(from_stage: WorkflowStage, to_stage: WorkflowStage) -> bool:
    """Return True if transitioning from ``from_stage`` to ``to_stage`` is permitted."""
    if from_stage == to_stage:
        return True
    return to_stage in TRANSITION_TABLE[from_stage]


def route_next_stage(state: WorkflowState) -> WorkflowStage:
    """Compute the canonical next workflow stage deterministically from ``state``."""
    if state.iteration_count >= state.max_iterations and state.stage not in {
        WorkflowStage.DELIVERED,
        WorkflowStage.FAILED,
    }:
        return WorkflowStage.FAILED

    stage = state.stage
    if stage in TERMINAL_STAGES:
        return stage

    if stage == WorkflowStage.INIT:
        return WorkflowStage.PLANNING

    if stage == WorkflowStage.PLANNING:
        return WorkflowStage.GATE_SPEC_ARCH

    if stage == WorkflowStage.GATE_SPEC_ARCH:
        if state.pending_gate_id is not None:
            return WorkflowStage.GATE_SPEC_ARCH
        return WorkflowStage.TASK_PLANNING

    if stage == WorkflowStage.TASK_PLANNING:
        return WorkflowStage.GATE_TASK_PLAN

    if stage == WorkflowStage.GATE_TASK_PLAN:
        if state.pending_gate_id is not None:
            return WorkflowStage.GATE_TASK_PLAN
        return WorkflowStage.DISPATCH

    if stage == WorkflowStage.DISPATCH:
        if state.high_risk_reason and not state.high_risk_approved:
            return WorkflowStage.GATE_HIGH_RISK
        return WorkflowStage.IMPLEMENT

    if stage == WorkflowStage.IMPLEMENT:
        if state.high_risk_reason and not state.high_risk_approved:
            return WorkflowStage.GATE_HIGH_RISK
        return WorkflowStage.VERIFY

    if stage == WorkflowStage.GATE_HIGH_RISK:
        if state.pending_gate_id is not None:
            return WorkflowStage.GATE_HIGH_RISK
        return state.resume_stage or WorkflowStage.VERIFY

    if stage == WorkflowStage.VERIFY:
        if state.high_risk_reason and not state.high_risk_approved:
            return WorkflowStage.GATE_HIGH_RISK
        return WorkflowStage.INTEGRATE

    if stage == WorkflowStage.INTEGRATE:
        if state.high_risk_reason and not state.high_risk_approved:
            return WorkflowStage.GATE_HIGH_RISK
        return WorkflowStage.GATE_DELIVERY

    if stage == WorkflowStage.GATE_DELIVERY:
        if state.pending_gate_id is not None:
            return WorkflowStage.GATE_DELIVERY
        return WorkflowStage.DELIVERED

    raise WorkflowError(
        f"Unsupported workflow stage: {stage}",
        code="UNSUPPORTED_WORKFLOW_STAGE",
        context={"stage": str(stage)},
    )
