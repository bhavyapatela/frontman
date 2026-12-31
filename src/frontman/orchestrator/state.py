from enum import StrEnum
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
    stage: WorkflowStage = WorkflowStage.INIT
    active_task_ids: list[UUID] = Field(default_factory=list)
    pending_gate_id: UUID | None = None
    last_error: str | None = None
    feedback: str | None = None
