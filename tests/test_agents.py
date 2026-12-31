from pathlib import Path
from uuid import uuid4

import pytest

from frontman.agents.architect import ArchitectAgent
from frontman.agents.contracts import (
    AcceptanceCriterion,
    AgentContext,
    AgentRole,
    AgentStatus,
    ArchitectInput,
    ImplementerInput,
    PlannerInput,
    TaskDraft,
    TaskPlannerInput,
    VerificationDecision,
    VerifierInput,
)
from frontman.agents.implementer import ImplementerAgent
from frontman.agents.planner import PlannerAgent
from frontman.agents.task_planner import TaskPlannerAgent
from frontman.agents.verifier import VerifierAgent
from frontman.llm.contracts import LLMRequest, LLMResponse
from frontman.verification.runner import CheckResult, VerificationReport


class _MockLLM:
    def __init__(self, parsed: object) -> None:
        self._parsed = parsed

    async def complete(self, request: LLMRequest) -> LLMResponse:
        return LLMResponse(
            content="{}",
            parsed=self._parsed,  # type: ignore[arg-type]
            provider="groq",
            model="llama-3.3-70b-versatile",
            prompt_tokens=10,
            completion_tokens=10,
            total_tokens=20,
        )


class _MockRunner:
    def __init__(self, decision: VerificationDecision) -> None:
        self._decision = decision

    def run(self, worktree_path: Path) -> VerificationReport:
        return VerificationReport(
            decision=self._decision,
            checks=[CheckResult(name="pytest", status="passed", returncode=0)],
            evidence_summary="pytest=passed",
            evidence_checksum="sha256:ok",
        )


@pytest.mark.asyncio
async def test_planner_architect_implementer_and_verifier_agents(tmp_path: Path) -> None:
    ctx = AgentContext(project_id=uuid4(), task_id=uuid4())

    from frontman.agents.planner import _PlannerPayload

    planner = PlannerAgent(
        _MockLLM(
            _PlannerPayload(
                functional_requirements=["FR1"],
                non_functional_requirements=["NFR1"],
                missing_information=[],
                assumptions=["A1"],
                risks=["R1"],
            )
        )
    )
    p_out = await planner.run(PlannerInput(context=ctx, instructions="Plan", raw_idea="CLI"))
    assert p_out.status == AgentStatus.SUCCEEDED
    assert p_out.functional_requirements == ["FR1"]

    from frontman.agents.architect import _ArchitectPayload

    architect = ArchitectAgent(
        _MockLLM(
            _ArchitectPayload(
                components=["CLI"],
                interfaces=["LLMProvider"],
                data_flows=["CLI->Orch"],
                technology_tradeoffs=["PG"],
                architectural_risks=[],
            )
        )
    )
    a_out = await architect.run(ArchitectInput(context=ctx, instructions="Arch"))
    assert a_out.components == ["CLI"]

    from frontman.agents.implementer import _ImplementerPayload

    impl = ImplementerAgent(
        _MockLLM(
            _ImplementerPayload(
                changed_files=["src/a.py"],
                summary="Done",
                blockers=[],
            )
        )
    )
    i_out = await impl.run(
        ImplementerInput(
            context=ctx,
            instructions="Code",
            task_id=uuid4(),
            worktree_path=str(tmp_path),
            acceptance_criteria=[AcceptanceCriterion(id="AC1", description="Works")],
        )
    )
    assert i_out.status == AgentStatus.SUCCEEDED

    verifier = VerifierAgent(runner=_MockRunner(VerificationDecision.PASS))  # type: ignore[arg-type]
    v_out = await verifier.run(
        VerifierInput(
            context=ctx,
            instructions="Verify",
            task_id=uuid4(),
            worktree_path=str(tmp_path),
            acceptance_criteria=[AcceptanceCriterion(id="AC1", description="Works")],
        )
    )
    assert v_out.decision == VerificationDecision.PASS
    assert len(v_out.evidence_refs) == 1
    assert all(c.verified for c in v_out.criteria_evaluation)


@pytest.mark.asyncio
async def test_planner_needs_input_and_spec_summary() -> None:
    ctx = AgentContext(project_id=uuid4())
    from frontman.agents.planner import _PlannerPayload

    planner = PlannerAgent(
        _MockLLM(
            _PlannerPayload(
                functional_requirements=["FR1"],
                non_functional_requirements=[],
                missing_information=["Which database driver?"],
                assumptions=[],
                risks=[],
            )
        )
    )
    clarify_out = await planner.run(
        PlannerInput(
            context=ctx,
            instructions="Plan",
            raw_idea="Build service",
            require_clarification=True,
        )
    )
    assert clarify_out.status == AgentStatus.NEEDS_INPUT
    assert clarify_out.missing_information == ["Which database driver?"]
    assert "Build service" in clarify_out.spec_summary

    non_blocking_out = await planner.run(
        PlannerInput(
            context=ctx,
            instructions="Plan",
            raw_idea="Build service",
            require_clarification=False,
        )
    )
    assert non_blocking_out.status == AgentStatus.SUCCEEDED


@pytest.mark.asyncio
async def test_task_planner_valid_dag_and_verifier_failure(tmp_path: Path) -> None:
    ctx = AgentContext(project_id=uuid4(), task_id=uuid4())
    from frontman.agents.task_planner import _TaskPlanPayload

    tp = TaskPlannerAgent(
        _MockLLM(
            _TaskPlanPayload(
                tasks=[
                    TaskDraft(
                        key="t1",
                        title="Core",
                        description="Implement core",
                        acceptance_criteria="Unit tests pass",
                    ),
                    TaskDraft(
                        key="t2",
                        title="CLI",
                        description="Wire CLI",
                        acceptance_criteria="CLI tests pass",
                        depends_on=["t1"],
                    ),
                ]
            )
        )
    )
    tp_out = await tp.run(TaskPlannerInput(context=ctx, instructions="Decompose"))
    assert tp_out.status == AgentStatus.SUCCEEDED
    assert tp_out.metadata.agent_role == AgentRole.TASK_PLANNER
    assert [t.key for t in tp_out.tasks] == ["t1", "t2"]

    class _FailRunner:
        def run(self, worktree_path: Path) -> VerificationReport:
            _ = worktree_path
            return VerificationReport(
                decision=VerificationDecision.FAIL,
                checks=[
                    CheckResult(name="pytest", status="failed", returncode=1, output="1 failed"),
                    CheckResult(name="mypy", status="missing"),
                ],
                missing_capabilities=["missing_typechecker"],
                evidence_summary="pytest=failed; mypy=missing",
                evidence_checksum="sha256:fail",
            )

    verifier = VerifierAgent(runner=_FailRunner())  # type: ignore[arg-type]
    v_out = await verifier.run(
        VerifierInput(
            context=ctx,
            instructions="Verify",
            task_id=uuid4(),
            worktree_path=str(tmp_path),
            acceptance_criteria=[AcceptanceCriterion(id="AC1", description="Tests pass")],
        )
    )
    assert v_out.status == AgentStatus.FAILED
    assert v_out.decision == VerificationDecision.FAIL
    assert v_out.failed_checks == ["pytest"]
    assert not any(c.verified for c in v_out.criteria_evaluation)
    assert v_out.recommendations
