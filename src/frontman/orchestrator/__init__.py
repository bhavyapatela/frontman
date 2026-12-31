from importlib import import_module
from typing import TYPE_CHECKING, Any

from frontman.orchestrator.approvals import (
    ApprovalError,
    ApprovalGateRecord,
    ApprovalManager,
    GateType,
)
from frontman.orchestrator.artifacts import (
    ARTIFACT_LIFECYCLE_ORDER,
    ArtifactRecord,
    ArtifactService,
)
from frontman.orchestrator.claiming import (
    TASK_TRANSITIONS,
    VALID_TASK_STATUSES,
    claim_next_tasks,
    complete_task,
    fail_task,
    propagate_blocked_dependents,
    release_claim,
    transition_task_status,
)
from frontman.orchestrator.graph import (
    TRANSITION_TABLE,
    FrontmanStateGraph,
    route_next_stage,
    validate_transition,
)
from frontman.orchestrator.recovery import RecoveryAction, RecoveryManager, RecoveryPlan
from frontman.orchestrator.state import (
    WorkflowStage,
    WorkflowState,
    compute_checkpoint_checksum,
)

if TYPE_CHECKING:
    from frontman.orchestrator.factory import (
        ArtifactSummary,
        DeliveryOutcome,
        FactoryOrchestrator,
        GateSummary,
        LogEntrySummary,
        ProjectInspection,
        ProjectSummary,
        TaskSummary,
        TokenUsageSummary,
        WorkflowProgress,
    )
    from frontman.orchestrator.integrator import IntegrationCoordinator, IntegrationResult
    from frontman.orchestrator.scheduler import TaskScheduleOutcome, TaskScheduler
    from frontman.orchestrator.workflow import FrontmanWorkflow

_LAZY_EXPORTS = {
    "ArtifactSummary": "factory",
    "DeliveryOutcome": "factory",
    "FactoryOrchestrator": "factory",
    "GateSummary": "factory",
    "LogEntrySummary": "factory",
    "ProjectInspection": "factory",
    "ProjectSummary": "factory",
    "TaskSummary": "factory",
    "TokenUsageSummary": "factory",
    "WorkflowProgress": "factory",
    "IntegrationCoordinator": "integrator",
    "IntegrationResult": "integrator",
    "TaskScheduleOutcome": "scheduler",
    "TaskScheduler": "scheduler",
    "FrontmanWorkflow": "workflow",
}


def __getattr__(name: str) -> Any:
    module_name = _LAZY_EXPORTS.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module = import_module(f"frontman.orchestrator.{module_name}")
    value = getattr(module, name)
    globals()[name] = value
    return value


__all__ = [
    "ARTIFACT_LIFECYCLE_ORDER",
    "TASK_TRANSITIONS",
    "TRANSITION_TABLE",
    "VALID_TASK_STATUSES",
    "ApprovalError",
    "ApprovalGateRecord",
    "ApprovalManager",
    "ArtifactRecord",
    "ArtifactService",
    "ArtifactSummary",
    "DeliveryOutcome",
    "FactoryOrchestrator",
    "FrontmanStateGraph",
    "FrontmanWorkflow",
    "GateSummary",
    "GateType",
    "IntegrationCoordinator",
    "IntegrationResult",
    "LogEntrySummary",
    "ProjectInspection",
    "ProjectSummary",
    "RecoveryAction",
    "RecoveryManager",
    "RecoveryPlan",
    "TaskScheduleOutcome",
    "TaskScheduler",
    "TaskSummary",
    "TokenUsageSummary",
    "WorkflowProgress",
    "WorkflowStage",
    "WorkflowState",
    "claim_next_tasks",
    "complete_task",
    "compute_checkpoint_checksum",
    "fail_task",
    "propagate_blocked_dependents",
    "release_claim",
    "route_next_stage",
    "transition_task_status",
    "validate_transition",
]
