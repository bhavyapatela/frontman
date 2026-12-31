import uuid
from collections import deque
from collections.abc import Sequence
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Protocol, cast

from pydantic import BaseModel, Field

from frontman.workspace.safety import SafetyEvaluation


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


class SecurityAuditLogRepositoryProtocol(Protocol):
    def record(
        self,
        session: Any,
        *,
        project_id: uuid.UUID,
        event_type: str,
        severity: str,
        actor: str,
        decision: str,
        reason: str,
        details: dict[str, Any] | None = None,
        task_id: uuid.UUID | None = None,
    ) -> Any: ...


class SecurityAuditService:
    def __init__(
        self,
        repository: SecurityAuditLogRepositoryProtocol | None = None,
        *,
        max_in_memory_events: int = 10_000,
    ) -> None:
        if max_in_memory_events <= 0:
            raise ValueError("max_in_memory_events must be a positive integer.")
        self._repository = repository
        self._events: deque[SecurityAuditEvent] = deque(maxlen=max_in_memory_events)

    @property
    def events(self) -> list[SecurityAuditEvent]:
        return list(self._events)

    def _resolve_repository(self) -> SecurityAuditLogRepositoryProtocol | None:
        if self._repository is not None:
            return self._repository
        try:
            from frontman.db import repositories

            repo_cls = getattr(repositories, "SecurityAuditLogRepository", None)
            if repo_cls is not None:
                resolved = cast(SecurityAuditLogRepositoryProtocol, repo_cls())
                self._repository = resolved
                return resolved
        except ImportError:
            return None
        return None

    def record_event(
        self,
        *,
        event_type: str,
        decision: str,
        reason: str,
        actor: str = "system",
        severity: AuditSeverity | str | None = None,
        project_id: uuid.UUID | None = None,
        task_id: uuid.UUID | None = None,
        details: dict[str, Any] | None = None,
        session: Any | None = None,
    ) -> SecurityAuditEvent:
        resolved_severity = classify_severity(
            event_type,
            decision,
            explicit_severity=severity,
        )
        event = SecurityAuditEvent(
            project_id=project_id,
            task_id=task_id,
            event_type=event_type,
            severity=resolved_severity,
            actor=actor,
            decision=decision,
            reason=reason,
            details=dict(details) if details is not None else {},
        )
        self._events.append(event)

        if session is not None and project_id is not None:
            repo = self._resolve_repository()
            if repo is not None:
                repo.record(
                    session,
                    project_id=project_id,
                    task_id=task_id,
                    event_type=event.event_type,
                    severity=event.severity.value,
                    actor=event.actor,
                    decision=event.decision,
                    reason=event.reason,
                    details=event.details,
                )

        return event

    def record_command_evaluation(
        self,
        command: Sequence[str],
        evaluation: SafetyEvaluation,
        *,
        actor: str = "command_runner",
        project_id: uuid.UUID | None = None,
        task_id: uuid.UUID | None = None,
        session: Any | None = None,
    ) -> SecurityAuditEvent:
        return self.record_event(
            event_type=evaluation.category,
            decision=evaluation.decision.value,
            reason=evaluation.reason,
            actor=actor,
            project_id=project_id,
            task_id=task_id,
            details={"command": list(command)},
            session=session,
        )

    def list_events(
        self,
        *,
        project_id: uuid.UUID | None = None,
        min_severity: AuditSeverity | None = None,
    ) -> list[SecurityAuditEvent]:
        order = {
            AuditSeverity.INFO: 0,
            AuditSeverity.LOW: 1,
            AuditSeverity.MEDIUM: 2,
            AuditSeverity.HIGH: 3,
            AuditSeverity.CRITICAL: 4,
        }
        threshold = order[min_severity] if min_severity is not None else 0
        return [
            event
            for event in self._events
            if (project_id is None or event.project_id == project_id)
            and order[event.severity] >= threshold
        ]

    def requires_high_risk_gate(self, events: Sequence[SecurityAuditEvent] | None = None) -> bool:
        target = events if events is not None else self._events
        return requires_high_risk_gate(target)

    def should_block_workflow(self, events: Sequence[SecurityAuditEvent] | None = None) -> bool:
        target = events if events is not None else self._events
        return should_block_workflow(target)


def requires_high_risk_gate(events: Sequence[SecurityAuditEvent]) -> bool:
    for event in events:
        if event.severity in {AuditSeverity.HIGH, AuditSeverity.CRITICAL}:
            return True
        if event.decision.lower() in {"require_approval", "block"}:
            return True
    return False


def should_block_workflow(events: Sequence[SecurityAuditEvent]) -> bool:
    return any(
        event.severity == AuditSeverity.CRITICAL and event.decision.lower() in {"deny", "block"}
        for event in events
    )
