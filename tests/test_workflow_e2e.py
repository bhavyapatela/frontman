from uuid import uuid4

import pytest

from frontman.agents.architect import ArchitectAgent, _ArchitectPayload
from frontman.agents.contracts import ArtifactType
from frontman.agents.planner import PlannerAgent, _PlannerPayload
from frontman.agents.task_planner import TaskDraft, TaskPlannerAgent, _TaskPlanPayload
from frontman.db.repositories import ExecutionLogRepository
from frontman.llm.contracts import LLMRequest, LLMResponse
from frontman.llm.mock_provider import DeterministicMockProvider
from frontman.orchestrator.artifacts import ArtifactService
from frontman.orchestrator.state import WorkflowStage, WorkflowState
from frontman.orchestrator.workflow import FrontmanWorkflow
from tests.test_factory_e2e import _InMemoryStore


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


@pytest.mark.asyncio
async def test_workflow_e2e_with_deterministic_mock_and_artifact_versioning() -> None:
    llm = DeterministicMockProvider()
    artifact_service = ArtifactService()
    wf = FrontmanWorkflow(
        planner=PlannerAgent(llm),
        architect=ArchitectAgent(llm),
        task_planner=TaskPlannerAgent(llm),
        artifact_service=artifact_service,
    )

    project_id = uuid4()
    state = WorkflowState(project_id=project_id)

    # First planning pass -> v1 requirements & spec
    state = await wf.step(state, raw_idea="Build Todo API")
    assert state.stage == WorkflowStage.GATE_SPEC_ARCH
    assert state.pending_gate_id is not None

    req_v1 = artifact_service.get_latest(None, project_id, ArtifactType.REQUIREMENTS)
    spec_v1 = artifact_service.get_latest(None, project_id, ArtifactType.SPEC)
    assert req_v1 is not None and req_v1.version == 1
    assert spec_v1 is not None and spec_v1.version == 1
    assert artifact_service.verify_integrity(req_v1) is True
    assert artifact_service.verify_integrity(spec_v1) is True

    # Reject spec_arch -> re-plan -> v2 requirements & spec
    state = wf.apply_gate_decision(state, approved=False, feedback="Include pagination")
    assert state.stage == WorkflowStage.PLANNING
    assert state.iteration_count == 1

    state = await wf.step(state)
    assert state.stage == WorkflowStage.GATE_SPEC_ARCH
    req_v2 = artifact_service.get_latest(None, project_id, ArtifactType.REQUIREMENTS)
    spec_v2 = artifact_service.get_latest(None, project_id, ArtifactType.SPEC)
    assert req_v2 is not None and req_v2.version == 2
    assert spec_v2 is not None and spec_v2.version == 2

    # Approve spec_arch -> TASK_PLANNING -> GATE_TASK_PLAN -> approve -> DISPATCH
    state = wf.apply_gate_decision(state, approved=True)
    assert state.stage == WorkflowStage.TASK_PLANNING
    assert req_v2.is_approved is True
    assert spec_v2.is_approved is True

    state = await wf.step(state)
    assert state.stage == WorkflowStage.GATE_TASK_PLAN
    arch_v1 = artifact_service.get_latest(None, project_id, ArtifactType.ARCHITECTURE)
    tp_v1 = artifact_service.get_latest(None, project_id, ArtifactType.TASK_PLAN)
    assert arch_v1 is not None and artifact_service.verify_integrity(arch_v1) is True
    assert tp_v1 is not None and artifact_service.verify_integrity(tp_v1) is True

    state = wf.apply_gate_decision(state, approved=True)
    assert state.stage == WorkflowStage.DISPATCH
    assert arch_v1.is_approved is True
    assert tp_v1.is_approved is True

    # High-risk pause & resume
    state = wf.escalate_high_risk(
        state,
        reason="Verification needs schema migration",
        resume_stage=WorkflowStage.VERIFY,
    )
    assert state.stage == WorkflowStage.GATE_HIGH_RISK
    state = wf.apply_gate_decision(state, approved=True)
    assert state.stage == WorkflowStage.VERIFY
    assert state.high_risk_approved is True

    # Final delivery gate rejection -> DISPATCH, then approval -> DELIVERED
    state.stage = WorkflowStage.GATE_DELIVERY
    state = wf.apply_gate_decision(state, approved=False, feedback="Missing smoke test")
    assert state.stage == WorkflowStage.DISPATCH
    assert state.iteration_count == 2

    state.stage = WorkflowStage.GATE_DELIVERY
    state = wf.apply_gate_decision(state, approved=True)
    assert state.stage == WorkflowStage.DELIVERED
    assert len(wf.checkpoints) > 0
    assert all(cp["checksum"].startswith("sha256:") for cp in wf.checkpoints)


@pytest.mark.asyncio
async def test_workflow_planning_needs_input_logs_clarification_and_pauses_at_gate() -> None:
    provider = DeterministicMockProvider()
    provider.enqueue_for_schema(
        "_PlannerPayload",
        _PlannerPayload(
            functional_requirements=["Support login"],
            non_functional_requirements=["HTTPS only"],
            missing_information=["Which OAuth provider should be supported?"],
            assumptions=[],
            risks=[],
            requires_input=True,
        ),
    )

    store = _InMemoryStore()
    log_repo = ExecutionLogRepository()
    wf = FrontmanWorkflow(
        planner=PlannerAgent(provider),
        architect=ArchitectAgent(provider),
        task_planner=TaskPlannerAgent(provider),
        session_factory=store.session_factory(),
        log_repo=log_repo,
    )

    project_id = uuid4()
    state = WorkflowState(project_id=project_id)
    updated = await wf.step(state, raw_idea="Build auth service")

    assert updated.stage == WorkflowStage.GATE_SPEC_ARCH
    assert updated.pending_gate_id is not None
    assert ArtifactType.REQUIREMENTS.value in updated.artifact_ids
    assert ArtifactType.SPEC.value in updated.artifact_ids
    clarification_logs = [
        lg
        for lg in store.exec_logs
        if lg.action == "clarification_requested" and lg.status == "needs_input"
    ]
    assert len(clarification_logs) == 1
    assert clarification_logs[0].details == {
        "missing_information": ["Which OAuth provider should be supported?"]
    }
