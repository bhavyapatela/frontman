import hashlib
import json
from collections.abc import Mapping
from enum import StrEnum
from typing import Any
from uuid import UUID

from pydantic import BaseModel, Field


class WorkflowStage(StrEnum):
    INIT = "init"
    PLANNING = "planning"
    GATE_SPEC_ARCH = "gate_spec_arch"
    TASK_PLANNING = "task_planning"
    GATE_TASK_PLAN = "gate_task_plan"
    DISPATCH = "dispatch"
    IMPLEMENT = "implement"
    GATE_HIGH_RISK = "gate_high_risk"
    VERIFY = "verify"
    INTEGRATE = "integrate"
    GATE_DELIVERY = "gate_delivery"
    DELIVERED = "delivered"
    FAILED = "failed"
    BLOCKED = "blocked"


class WorkflowState(BaseModel):
    project_id: UUID
    run_id: UUID | None = None
    raw_idea: str = ""
    stage: WorkflowStage = WorkflowStage.INIT
    active_task_ids: list[UUID] = Field(default_factory=list)
    artifact_ids: dict[str, UUID] = Field(default_factory=dict)
    pending_gate_id: UUID | None = None
    high_risk_reason: str | None = None
    resume_stage: WorkflowStage | None = None
    high_risk_approved: bool = False
    iteration_count: int = Field(default=0, ge=0)
    max_iterations: int = Field(default=10, ge=1)
    delivery_report_id: UUID | None = None
    last_error: str | None = None
    feedback: str | None = None

    def to_checkpoint_payload(self) -> dict[str, Any]:
        """Serialize workflow state into a JSON-compatible checkpoint dictionary."""
        return self.model_dump(mode="json")

    @classmethod
    def from_checkpoint_payload(cls, payload: Mapping[str, Any]) -> "WorkflowState":
        """Reconstruct a validated WorkflowState from a checkpoint payload."""
        return cls.model_validate(dict(payload))


def compute_checkpoint_checksum(payload: Mapping[str, Any]) -> str:
    """Compute canonical SHA-256 checksum for a workflow checkpoint payload."""
    canonical = json.dumps(dict(payload), sort_keys=True, separators=(",", ":"), default=str)
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return f"sha256:{digest}"
