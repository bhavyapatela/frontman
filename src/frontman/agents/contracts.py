from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any, Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator


class AgentRole(StrEnum):
    PLANNER = "planner"
    ARCHITECT = "architect"
    TASK_PLANNER = "task_planner"
    IMPLEMENTER = "implementer"
    VERIFIER = "verifier"
    SECURITY_REVIEWER = "security_reviewer"
    DELIVERY_COORDINATOR = "delivery_coordinator"


class AgentStatus(StrEnum):
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    BLOCKED = "blocked"
    NEEDS_INPUT = "needs_input"


class ArtifactType(StrEnum):
    REQUIREMENTS = "requirements"
    SPEC = "spec"
    ARCHITECTURE = "architecture"
    TASK_PLAN = "task_plan"
    IMPLEMENTATION = "implementation"
    VERIFICATION_EVIDENCE = "verification_evidence"
    DELIVERY_REPORT = "delivery_report"


class ErrorCategory(StrEnum):
    INVALID_OUTPUT = "invalid_output"
    MISSING_CONTEXT = "missing_context"
    EXECUTION_FAILURE = "execution_failure"
    TIMEOUT = "timeout"
    TOKEN_LIMIT_EXHAUSTED = "token_limit_exhausted"
    TOOL_FAILURE = "tool_failure"
    VERIFICATION_FAILURE = "verification_failure"


class VerificationDecision(StrEnum):
    PASS = "PASS"
    FAIL = "FAIL"
    BLOCKED = "BLOCKED"
    INCONCLUSIVE = "INCONCLUSIVE"


class ArtifactReference(BaseModel):
    model_config = ConfigDict(frozen=True)

    artifact_id: UUID
    artifact_type: ArtifactType
    version: int = Field(ge=1)
    checksum: str = Field(min_length=1)
    summary: str | None = None


class AcceptanceCriterion(BaseModel):
    id: str = Field(min_length=1)
    description: str = Field(min_length=1)
    verified: bool = False


class AgentError(BaseModel):
    category: ErrorCategory
    message: str = Field(min_length=1)
    recoverable: bool
    details: dict[str, Any] = Field(default_factory=dict)


class AgentExecutionMetadata(BaseModel):
    model_config = ConfigDict(frozen=True)

    execution_id: UUID = Field(default_factory=uuid4)
    agent_role: AgentRole
    started_at: datetime
    completed_at: datetime | None = None
    model: str | None = None
    prompt_tokens: int | None = Field(default=None, ge=0)
    completion_tokens: int | None = Field(default=None, ge=0)


class AgentContext(BaseModel):
    project_id: UUID
    task_id: UUID | None = None
    artifact_refs: list[ArtifactReference] = Field(default_factory=list)
    scoped_files: list[str] = Field(default_factory=list)
    file_snippets: dict[str, str] = Field(default_factory=dict)
    blocked_files: list[str] = Field(default_factory=list)
    provenance: str | None = None


class AgentInput(BaseModel):
    context: AgentContext
    instructions: str = Field(min_length=1)


class AgentOutput(BaseModel):
    status: AgentStatus
    metadata: AgentExecutionMetadata
    errors: list[AgentError] = Field(default_factory=list)


class PlannerInput(AgentInput):
    raw_idea: str = Field(min_length=1)
    feedback: str | None = None
    require_clarification: bool = False


class PlannerOutput(AgentOutput):
    functional_requirements: list[str] = Field(default_factory=list)
    non_functional_requirements: list[str] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)
    spec_summary: str = ""


class ArchitectInput(AgentInput):
    constraints: list[str] = Field(default_factory=list)
    feedback: str | None = None


class ArchitectOutput(AgentOutput):
    components: list[str] = Field(default_factory=list)
    interfaces: list[str] = Field(default_factory=list)
    data_flows: list[str] = Field(default_factory=list)
    technology_tradeoffs: list[str] = Field(default_factory=list)
    architectural_risks: list[str] = Field(default_factory=list)


class TaskDraft(BaseModel):
    key: str = Field(min_length=1)
    title: str = Field(min_length=1)
    description: str = Field(min_length=1)
    acceptance_criteria: str = Field(min_length=1)
    depends_on: list[str] = Field(default_factory=list)


class TaskPlannerInput(AgentInput):
    feedback: str | None = None


class TaskPlannerOutput(AgentOutput):
    tasks: list[TaskDraft] = Field(default_factory=list)


class FileEdit(BaseModel):
    path: str = Field(min_length=1)
    content: str = ""
    action: Literal["create", "update", "delete"]


class ImplementerInput(AgentInput):
    task_id: UUID
    worktree_path: str = Field(min_length=1)
    acceptance_criteria: list[AcceptanceCriterion] = Field(min_length=1)


class ImplementerOutput(AgentOutput):
    changed_files: list[str] = Field(default_factory=list)
    summary: str = ""
    blockers: list[str] = Field(default_factory=list)
    applied_edits: list[FileEdit] = Field(default_factory=list)
    commit_sha: str | None = None


class VerificationFinding(BaseModel):
    severity: str = Field(min_length=1)
    message: str = Field(min_length=1)
    location: str | None = None


class VerifierInput(AgentInput):
    task_id: UUID
    worktree_path: str = Field(min_length=1)
    acceptance_criteria: list[AcceptanceCriterion] = Field(min_length=1)
    changed_files: list[str] = Field(default_factory=list)


class VerifierOutput(AgentOutput):
    decision: VerificationDecision
    criteria_evaluation: list[AcceptanceCriterion] = Field(default_factory=list)
    evidence_refs: list[ArtifactReference] = Field(default_factory=list)
    failed_checks: list[str] = Field(default_factory=list)
    findings: list[VerificationFinding] = Field(default_factory=list)
    recommendations: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _require_evidence_for_pass(self) -> "VerifierOutput":
        if self.decision == VerificationDecision.PASS:
            if not self.evidence_refs:
                raise ValueError("PASS decision requires at least one evidence_ref.")
            if self.failed_checks:
                raise ValueError("PASS decision cannot have failed_checks.")
        return self


class SecurityReviewInput(AgentInput):
    worktree_path: str = Field(min_length=1)
    changed_files: list[str] = Field(default_factory=list)


class SecurityReviewOutput(AgentOutput):
    decision: VerificationDecision
    findings: list[VerificationFinding] = Field(default_factory=list)


class DeliveryReportInput(AgentInput):
    project_name: str = ""
    raw_idea: str = ""
    artifacts: list[ArtifactReference] = Field(default_factory=list)
    task_results: list[dict[str, Any]] = Field(default_factory=list)
    total_tasks: int = Field(default=0, ge=0)
    completed_tasks: int = Field(default=0, ge=0)
    verification_evidence: list[ArtifactReference] = Field(default_factory=list)
    verification_decision: VerificationDecision | None = None
    security_review: SecurityReviewOutput | None = None
    total_tokens: int = Field(default=0, ge=0)
    estimated_cost_usd: Decimal = Field(default=Decimal("0"), ge=0)


class DeliveryReportOutput(AgentOutput):
    summary: str = ""
    highlights: list[str] = Field(default_factory=list)
    recommendations: list[str] = Field(default_factory=list)
    release_ready: bool = False
    artifact_refs: list[ArtifactReference] = Field(default_factory=list)
    total_tasks: int = Field(default=0, ge=0)
    completed_tasks: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)
    estimated_cost_usd: Decimal = Field(default=Decimal("0"), ge=0)
