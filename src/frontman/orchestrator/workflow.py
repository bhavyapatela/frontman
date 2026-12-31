from uuid import uuid4

from frontman.agents.architect import ArchitectAgent
from frontman.agents.contracts import AgentContext, ArchitectInput, PlannerInput
from frontman.agents.planner import PlannerAgent
from frontman.agents.task_planner import TaskPlannerAgent, TaskPlannerInput
from frontman.orchestrator.state import WorkflowStage, WorkflowState


class FrontmanWorkflow:
    def __init__(
        self,
        planner: PlannerAgent,
        architect: ArchitectAgent,
        task_planner: TaskPlannerAgent,
    ) -> None:
        self._planner = planner
        self._architect = architect
        self._task_planner = task_planner

    async def step(self, state: WorkflowState, *, raw_idea: str = "") -> WorkflowState:
        ctx = AgentContext(project_id=state.project_id)

        if state.stage == WorkflowStage.INIT:
            state.stage = WorkflowStage.PLANNING

        if state.stage == WorkflowStage.PLANNING:
            await self._planner.run(
                PlannerInput(
                    context=ctx,
                    instructions="Produce structured requirements.",
                    raw_idea=raw_idea or "Software project",
                    feedback=state.feedback,
                )
            )
            state.stage = WorkflowStage.GATE_SPEC_ARCH
            state.pending_gate_id = uuid4()
            return state

        if state.stage == WorkflowStage.TASK_PLANNING:
            await self._architect.run(
                ArchitectInput(
                    context=ctx,
                    instructions="Produce technical architecture.",
                    feedback=state.feedback,
                )
            )
            await self._task_planner.run(
                TaskPlannerInput(
                    context=ctx,
                    instructions="Decompose into dependency-aware tasks.",
                    feedback=state.feedback,
                )
            )
            state.stage = WorkflowStage.GATE_TASK_PLAN
            state.pending_gate_id = uuid4()
            return state

        return state

    def apply_gate_decision(
        self, state: WorkflowState, *, approved: bool, feedback: str | None = None
    ) -> WorkflowState:
        state.pending_gate_id = None
        state.feedback = feedback
        if state.stage == WorkflowStage.GATE_SPEC_ARCH:
            state.stage = WorkflowStage.TASK_PLANNING if approved else WorkflowStage.PLANNING
        elif state.stage == WorkflowStage.GATE_TASK_PLAN:
            state.stage = WorkflowStage.DISPATCH if approved else WorkflowStage.TASK_PLANNING
        elif state.stage == WorkflowStage.GATE_DELIVERY:
            state.stage = WorkflowStage.DELIVERED if approved else WorkflowStage.DISPATCH
        return state
