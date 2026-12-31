from uuid import uuid4

import pytest

from frontman.agents.architect import ArchitectAgent, _ArchitectPayload
from frontman.agents.planner import PlannerAgent, _PlannerPayload
from frontman.agents.task_planner import TaskDraft, TaskPlannerAgent, _TaskPlanPayload
from frontman.llm.contracts import LLMRequest, LLMResponse
from frontman.orchestrator.state import WorkflowStage, WorkflowState
from frontman.orchestrator.workflow import FrontmanWorkflow


class _RouterMockLLM:
    async def complete(self, request: LLMRequest) -> LLMResponse:
        schema = request.response_schema
        if schema is _PlannerPayload:
            parsed: object = _PlannerPayload(
                functional_requirements=["FR1"],
                non_functional_requirements=["NFR1"],
                missing_information=[],
                assumptions=[],
                risks=[],
            )
        elif schema is _ArchitectPayload:
            parsed = _ArchitectPayload(
                components=["CLI"],
                interfaces=["LLMProvider"],
                data_flows=["CLI->Orch"],
                technology_tradeoffs=[],
                architectural_risks=[],
            )
        else:
            parsed = _TaskPlanPayload(
                tasks=[
                    TaskDraft(
                        key="t1",
                        title="Init",
                        description="Create module",
                        acceptance_criteria="Tests pass",
                    )
                ]
            )
        return LLMResponse(
            content="{}",
            parsed=parsed,  # type: ignore[arg-type]
            provider="groq",
            model="llama-3.3-70b-versatile",
        )


@pytest.mark.asyncio
async def test_workflow_planning_and_approval_gates() -> None:
    llm = _RouterMockLLM()
    wf = FrontmanWorkflow(
        planner=PlannerAgent(llm),
        architect=ArchitectAgent(llm),
        task_planner=TaskPlannerAgent(llm),
    )

    state = WorkflowState(project_id=uuid4())
    state = await wf.step(state, raw_idea="Build FRONTMAN")
    assert state.stage == WorkflowStage.GATE_SPEC_ARCH
    assert state.pending_gate_id is not None

    state = wf.apply_gate_decision(state, approved=False, feedback="Add auth reqs")
    assert state.stage == WorkflowStage.PLANNING

    state = await wf.step(state, raw_idea="Build FRONTMAN")
    state = wf.apply_gate_decision(state, approved=True)
    assert state.stage == WorkflowStage.TASK_PLANNING

    state = await wf.step(state)
    assert state.stage == WorkflowStage.GATE_TASK_PLAN

    state = wf.apply_gate_decision(state, approved=True)
    assert state.stage == WorkflowStage.DISPATCH
