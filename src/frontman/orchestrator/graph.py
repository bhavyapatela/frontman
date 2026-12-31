import inspect
from collections.abc import Awaitable, Callable, Mapping
from typing import Any, TypedDict

from frontman.core.errors import WorkflowError
from frontman.orchestrator.state import WorkflowStage, WorkflowState

_GRAPH_END = "__end__"
_ROUTER_NODE = "__router__"

_LANGGRAPH_END: Any
_LANGGRAPH_STATE_GRAPH: Any
try:
    from langgraph.graph import END as _LG_END
    from langgraph.graph import StateGraph as _LG_STATE_GRAPH

    _LANGGRAPH_END = _LG_END
    _LANGGRAPH_STATE_GRAPH = _LG_STATE_GRAPH
    LANGGRAPH_AVAILABLE = True
except ImportError:
    _LANGGRAPH_END = _GRAPH_END
    _LANGGRAPH_STATE_GRAPH = None
    LANGGRAPH_AVAILABLE = False

NodeHandler = Callable[[WorkflowState], WorkflowState | Awaitable[WorkflowState]]
CheckpointHook = Callable[[int, WorkflowStage, WorkflowState], Any]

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


def resolve_entry_target(state: WorkflowState) -> str:
    """Resolve the initial graph target node (or END if already paused/terminal)."""
    if state.stage in TERMINAL_STAGES:
        return _GRAPH_END
    if state.stage in PAUSABLE_GATES and state.pending_gate_id is not None:
        return _GRAPH_END
    return state.stage.value


def resolve_edge_target(current_stage: WorkflowStage, state: WorkflowState) -> str:
    """Resolve the outgoing edge target for ``current_stage`` using ``TRANSITION_TABLE``."""
    if state.iteration_count >= state.max_iterations and state.stage not in {
        WorkflowStage.DELIVERED,
        WorkflowStage.FAILED,
    }:
        if current_stage == WorkflowStage.FAILED:
            return _GRAPH_END
        return WorkflowStage.FAILED.value

    if current_stage in TERMINAL_STAGES:
        return _GRAPH_END

    if current_stage in PAUSABLE_GATES:
        if state.stage == current_stage and state.pending_gate_id is not None:
            return _GRAPH_END
        if state.stage != current_stage:
            if not validate_transition(current_stage, state.stage):
                raise WorkflowError(
                    f"Illegal workflow transition from {current_stage} to {state.stage}.",
                    code="ILLEGAL_WORKFLOW_TRANSITION",
                    context={"from_stage": str(current_stage), "to_stage": str(state.stage)},
                )
            return state.stage.value
        next_stage = route_next_stage(state)
        return _GRAPH_END if next_stage == current_stage else next_stage.value

    if state.stage != current_stage:
        if not validate_transition(current_stage, state.stage):
            raise WorkflowError(
                f"Illegal workflow transition from {current_stage} to {state.stage}.",
                code="ILLEGAL_WORKFLOW_TRANSITION",
                context={"from_stage": str(current_stage), "to_stage": str(state.stage)},
            )
        return state.stage.value

    next_stage = route_next_stage(state)
    return _GRAPH_END if next_stage == current_stage else next_stage.value


class _GraphEnvelope(TypedDict):
    wf_state: WorkflowState
    step_index: int


class FrontmanStateGraph:
    """Thin facade over LangGraph ``StateGraph`` with deterministic local fallback parity."""

    def __init__(
        self,
        nodes: Mapping[WorkflowStage, NodeHandler] | None = None,
        *,
        on_checkpoint: CheckpointHook | None = None,
        prefer_langgraph: bool = True,
    ) -> None:
        self._nodes: dict[WorkflowStage, NodeHandler] = dict(nodes) if nodes else {}
        self._on_checkpoint: CheckpointHook | None = on_checkpoint
        self._prefer_langgraph = prefer_langgraph
        self._compiled: Any | None = None

    @property
    def backend_name(self) -> str:
        if self._prefer_langgraph and LANGGRAPH_AVAILABLE:
            return "langgraph"
        return "local_fallback"

    def register_node(self, stage: WorkflowStage, handler: NodeHandler) -> None:
        """Register a sync or async node handler for ``stage``."""
        self._nodes[stage] = handler
        self._compiled = None

    def set_checkpoint_hook(self, hook: CheckpointHook | None) -> None:
        """Register or clear the checkpoint callback invoked after each executed step."""
        self._on_checkpoint = hook
        self._compiled = None

    async def _emit_checkpoint(
        self, step_index: int, executed_stage: WorkflowStage, state: WorkflowState
    ) -> None:
        if self._on_checkpoint is None:
            return
        result = self._on_checkpoint(step_index, executed_stage, state.model_copy(deep=True))
        if inspect.isawaitable(result):
            await result

    async def _invoke_node(self, stage: WorkflowStage, state: WorkflowState) -> WorkflowState:
        working = state.model_copy(deep=True)
        handler = self._nodes.get(stage)
        if handler is not None:
            result = handler(working)
            if inspect.isawaitable(result):
                working = await result
            else:
                working = result

        if working.iteration_count >= working.max_iterations and working.stage not in {
            WorkflowStage.DELIVERED,
            WorkflowStage.FAILED,
        }:
            working.stage = WorkflowStage.FAILED
            if not working.last_error:
                working.last_error = (
                    f"Maximum workflow iterations ({working.max_iterations}) exceeded."
                )

        target = resolve_edge_target(stage, working)
        if target != _GRAPH_END:
            working.stage = WorkflowStage(target)
        return working

    def _build_langgraph(self) -> Any:
        assert _LANGGRAPH_STATE_GRAPH is not None
        builder = _LANGGRAPH_STATE_GRAPH(_GraphEnvelope)
        path_map: dict[str, Any] = {stage.value: stage.value for stage in WorkflowStage}
        path_map[_GRAPH_END] = _LANGGRAPH_END

        async def _router(envelope: _GraphEnvelope) -> _GraphEnvelope:
            return envelope

        builder.add_node(_ROUTER_NODE, _router)
        builder.set_entry_point(_ROUTER_NODE)
        builder.add_conditional_edges(
            _ROUTER_NODE,
            lambda env: resolve_entry_target(env["wf_state"]),
            path_map,
        )

        for stage in WorkflowStage:

            def _make_node(bound_stage: WorkflowStage) -> Any:
                async def _node(envelope: _GraphEnvelope) -> _GraphEnvelope:
                    updated = await self._invoke_node(bound_stage, envelope["wf_state"])
                    await self._emit_checkpoint(envelope["step_index"], bound_stage, updated)
                    return {
                        "wf_state": updated,
                        "step_index": envelope["step_index"] + 1,
                    }

                return _node

            def _make_edge(bound_stage: WorkflowStage) -> Callable[[_GraphEnvelope], str]:
                def _edge(envelope: _GraphEnvelope) -> str:
                    return resolve_edge_target(bound_stage, envelope["wf_state"])

                return _edge

            builder.add_node(stage.value, _make_node(stage))
            builder.add_conditional_edges(stage.value, _make_edge(stage), path_map)

        return builder.compile()

    async def step(self, state: WorkflowState, *, step_index: int = 0) -> WorkflowState:
        """Execute a single workflow node step and emit a checkpoint if non-terminal."""
        working = state.model_copy(deep=True)
        if resolve_entry_target(working) == _GRAPH_END:
            return working
        executing_stage = working.stage
        updated = await self._invoke_node(executing_stage, working)
        await self._emit_checkpoint(step_index, executing_stage, updated)
        return updated

    async def run(self, state: WorkflowState, *, max_steps: int = 50) -> WorkflowState:
        """Execute workflow graph until a pause gate, terminal stage, or step limit."""
        if max_steps < 1:
            raise WorkflowError(
                "max_steps must be at least 1.",
                code="INVALID_MAX_STEPS",
                context={"max_steps": max_steps},
            )

        if self.backend_name == "langgraph":
            if self._compiled is None:
                self._compiled = self._build_langgraph()
            initial: _GraphEnvelope = {
                "wf_state": state.model_copy(deep=True),
                "step_index": 0,
            }
            result = await self._compiled.ainvoke(
                initial,
                config={"recursion_limit": max_steps + 5},
            )
            raw_state = result["wf_state"]
            if isinstance(raw_state, WorkflowState):
                return raw_state
            return WorkflowState.model_validate(raw_state)

        current = state.model_copy(deep=True)
        if resolve_entry_target(current) == _GRAPH_END:
            return current

        steps_executed = 0
        while steps_executed < max_steps:
            executing_stage = current.stage
            current = await self._invoke_node(executing_stage, current)
            await self._emit_checkpoint(steps_executed, executing_stage, current)
            steps_executed += 1
            if resolve_edge_target(executing_stage, current) == _GRAPH_END:
                return current

        raise WorkflowError(
            f"Workflow graph exceeded max_steps ({max_steps}).",
            code="WORKFLOW_STEP_LIMIT_EXCEEDED",
            context={"max_steps": max_steps, "stage": str(current.stage)},
        )
