import uuid
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


class AuditSeverity(StrEnum):
    INFO = "info"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


_CRITICAL_EVENT_TYPES = frozenset(
    {
        "secret_protection",
        "secret_access",
        "secret_exposure",
        "path_escape",
        "symlink_escape",
        "shell_injection",
        "network_exfiltration",
    }
)
_HIGH_EVENT_TYPES = frozenset(
    {
        "prompt_injection",
        "unsafe_code",
        "shell_interpreter",
        "destructive_op",
        "git_destructive_flag",
        "git_restriction",
        "python_restricted",
        "high_risk_finding",
        "command_denied",
    }
)
_MEDIUM_EVENT_TYPES = frozenset(
    {
        "git_approval",
        "high_risk_op",
        "approval_required",
        "git_unknown",
        "unknown_command",
    }
)


class SecurityAuditEvent(BaseModel):
    id: uuid.UUID = Field(default_factory=uuid.uuid4)
    project_id: uuid.UUID | None = None
    task_id: uuid.UUID | None = None
    event_type: str
    severity: AuditSeverity = AuditSeverity.INFO
    actor: str = "system"
    decision: str
    reason: str
    details: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


def classify_severity(
    event_type: str,
    decision: str,
    *,
    explicit_severity: AuditSeverity | str | None = None,
) -> AuditSeverity:
    if explicit_severity is not None:
        return AuditSeverity(str(explicit_severity).lower())

    etype = event_type.lower().strip()
    dec = decision.lower().strip()

    if etype in _CRITICAL_EVENT_TYPES:
        return AuditSeverity.CRITICAL
    if etype in _HIGH_EVENT_TYPES:
        return AuditSeverity.HIGH
    if dec in {"block", "deny"}:
        return AuditSeverity.HIGH
    if etype in _MEDIUM_EVENT_TYPES or dec == "require_approval":
        return AuditSeverity.MEDIUM
    if dec == "flag":
        return AuditSeverity.LOW
    return AuditSeverity.INFO
