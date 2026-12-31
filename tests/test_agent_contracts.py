from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

import pytest
from pydantic import ValidationError

from frontman.agents import (
    AcceptanceCriterion,
    AgentContext,
    AgentError,
    AgentExecutionMetadata,
    AgentRole,
    AgentStatus,
    ArchitectInput,
    ArchitectOutput,
    ArtifactReference,
    ArtifactType,
    DeliveryReportInput,
    DeliveryReportOutput,
    ErrorCategory,
    FileEdit,
    ImplementerInput,
    ImplementerOutput,
    PlannerInput,
    PlannerOutput,
    SecurityReviewInput,
    SecurityReviewOutput,
    TaskDraft,
    TaskPlannerInput,
    TaskPlannerOutput,
    VerificationDecision,
    VerificationFinding,
    VerifierInput,
    VerifierOutput,
)


def _meta(role: AgentRole) -> AgentExecutionMetadata:
    return AgentExecutionMetadata(
        agent_role=role,
        started_at=datetime.now(UTC),
        model="llama-3.3-70b-versatile",
        prompt_tokens=100,
        completion_tokens=50,
    )


def _context() -> AgentContext:
    return AgentContext(
        project_id=uuid4(),
        task_id=uuid4(),
        artifact_refs=[
            ArtifactReference(
                artifact_id=uuid4(),
                artifact_type=ArtifactType.SPEC,
                version=1,
                checksum="sha256:abc",
            )
        ],
        scoped_files=["src/frontman/core/config.py"],
        provenance="phase-3.4-test",
    )


def test_planner_and_architect_contracts_roundtrip() -> None:
    ctx = _context()
    p_in = PlannerInput(context=ctx, instructions="Extract reqs", raw_idea="Build CLI")
    assert p_in.raw_idea == "Build CLI"

    p_out = PlannerOutput(
        status=AgentStatus.SUCCEEDED,
        metadata=_meta(AgentRole.PLANNER),
        functional_requirements=["FR1"],
        assumptions=["A1"],
    )
    restored = PlannerOutput.model_validate_json(p_out.model_dump_json())
    assert restored.functional_requirements == ["FR1"]

    a_in = ArchitectInput(context=ctx, instructions="Design system", constraints=["PostgreSQL"])
    assert a_in.constraints == ["PostgreSQL"]
    a_out = ArchitectOutput(
        status=AgentStatus.SUCCEEDED,
        metadata=_meta(AgentRole.ARCHITECT),
        components=["Orchestrator", "LLMProvider"],
    )
    assert a_out.components == ["Orchestrator", "LLMProvider"]


def test_implementer_requires_acceptance_criteria() -> None:
    with pytest.raises(ValidationError):
        ImplementerInput(
            context=_context(),
            instructions="Implement",
            task_id=uuid4(),
            worktree_path=".worktrees/t1",
            acceptance_criteria=[],
        )

    out = ImplementerOutput(
        status=AgentStatus.SUCCEEDED,
        metadata=_meta(AgentRole.IMPLEMENTER),
        changed_files=["src/app.py"],
        summary="Added endpoint",
    )
    assert out.changed_files == ["src/app.py"]


def test_verifier_pass_requires_evidence_and_no_failed_checks() -> None:
    ctx = _context()
    v_in = VerifierInput(
        context=ctx,
        instructions="Verify",
        task_id=uuid4(),
        worktree_path=".worktrees/t1",
        acceptance_criteria=[AcceptanceCriterion(id="AC1", description="Tests pass")],
    )
    assert len(v_in.acceptance_criteria) == 1

    with pytest.raises(ValidationError, match="evidence_ref"):
        VerifierOutput(
            status=AgentStatus.SUCCEEDED,
            metadata=_meta(AgentRole.VERIFIER),
            decision=VerificationDecision.PASS,
            evidence_refs=[],
        )

    evidence = ArtifactReference(
        artifact_id=uuid4(),
        artifact_type=ArtifactType.VERIFICATION_EVIDENCE,
        version=1,
        checksum="sha256:testlog",
    )
    with pytest.raises(ValidationError, match="failed_checks"):
        VerifierOutput(
            status=AgentStatus.SUCCEEDED,
            metadata=_meta(AgentRole.VERIFIER),
            decision=VerificationDecision.PASS,
            evidence_refs=[evidence],
            failed_checks=["pytest"],
        )

    valid_pass = VerifierOutput(
        status=AgentStatus.SUCCEEDED,
        metadata=_meta(AgentRole.VERIFIER),
        decision=VerificationDecision.PASS,
        evidence_refs=[evidence],
        findings=[VerificationFinding(severity="info", message="All checks passed")],
    )
    assert valid_pass.decision == VerificationDecision.PASS


def test_structured_error_and_frozen_artifact_ref() -> None:
    err = AgentError(
        category=ErrorCategory.TOKEN_LIMIT_EXHAUSTED,
        message="Budget exceeded",
        recoverable=False,
        details={"limit": 20000},
    )
    assert err.recoverable is False

    ref = ArtifactReference(
        artifact_id=uuid4(),
        artifact_type=ArtifactType.ARCHITECTURE,
        version=2,
        checksum="sha256:xyz",
    )
    with pytest.raises(ValidationError):
        ref.version = 3  # type: ignore[misc]


def test_extended_roles_artifact_types_and_file_edit() -> None:
    assert AgentRole.TASK_PLANNER == "task_planner"
    assert AgentRole.SECURITY_REVIEWER == "security_reviewer"
    assert AgentRole.DELIVERY_COORDINATOR == "delivery_coordinator"
    assert ArtifactType.DELIVERY_REPORT == "delivery_report"

    edit = FileEdit(path="src/new.py", content="print('hi')\n", action="create")
    assert edit.action == "create"
    delete_edit = FileEdit(path="src/old.py", action="delete")
    assert delete_edit.content == ""

    with pytest.raises(ValidationError):
        FileEdit(path="src/bad.py", content="", action="rename")  # type: ignore[arg-type]


def test_task_planner_security_and_delivery_contracts_roundtrip() -> None:
    ctx = _context()
    draft = TaskDraft(
        key="t1",
        title="Setup DB",
        description="Add models",
        acceptance_criteria="Migrations apply cleanly",
        depends_on=[],
    )
    tp_in = TaskPlannerInput(context=ctx, instructions="Plan tasks", feedback="Keep small")
    assert tp_in.feedback == "Keep small"
    tp_out = TaskPlannerOutput(
        status=AgentStatus.SUCCEEDED,
        metadata=_meta(AgentRole.TASK_PLANNER),
        tasks=[draft],
    )
    assert TaskPlannerOutput.model_validate_json(tp_out.model_dump_json()).tasks[0].key == "t1"

    sr_in = SecurityReviewInput(
        context=ctx,
        instructions="Scan files",
        worktree_path=".worktrees/t1",
        changed_files=["src/app.py"],
    )
    assert sr_in.changed_files == ["src/app.py"]
    sr_out = SecurityReviewOutput(
        status=AgentStatus.SUCCEEDED,
        metadata=_meta(AgentRole.SECURITY_REVIEWER),
        decision=VerificationDecision.PASS,
        findings=[],
    )
    assert sr_out.decision == VerificationDecision.PASS

    dr_in = DeliveryReportInput(
        context=ctx,
        instructions="Synthesize delivery",
        project_name="Demo",
        total_tasks=2,
        completed_tasks=2,
        total_tokens=1500,
        estimated_cost_usd=Decimal("0.012500"),
    )
    assert dr_in.total_tasks == 2
    dr_out = DeliveryReportOutput(
        status=AgentStatus.SUCCEEDED,
        metadata=_meta(AgentRole.DELIVERY_COORDINATOR),
        summary="Delivered cleanly",
        recommendations=["Tag release"],
        release_ready=True,
        total_tasks=2,
        completed_tasks=2,
        total_tokens=1500,
        estimated_cost_usd=Decimal("0.012500"),
    )
    restored = DeliveryReportOutput.model_validate_json(dr_out.model_dump_json())
    assert restored.release_ready is True
    assert restored.estimated_cost_usd == Decimal("0.012500")
    assert (
        PlannerOutput(
            status=AgentStatus.SUCCEEDED,
            metadata=_meta(AgentRole.PLANNER),
        ).spec_summary
        == ""
    )
