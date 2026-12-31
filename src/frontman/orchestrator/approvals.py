import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum

from sqlalchemy import select
from sqlalchemy.orm import Session

from frontman.core.errors import ApprovalWorkflowError
from frontman.db.models import ApprovalGate
from frontman.db.repositories import ExecutionLogRepository
from frontman.security.audit import AuditSeverity, SecurityAuditService


class ApprovalError(ApprovalWorkflowError):
    """Raised when approval gate lookup, validation, or resolution fails."""

    default_code = "APPROVAL_ERROR"


class GateType(StrEnum):
    SPEC_ARCH = "spec_arch"
    TASK_PLAN = "task_plan"
    HIGH_RISK = "high_risk"
    FINAL_DELIVERY = "final_delivery"


@dataclass
class ApprovalGateRecord:
    """In-memory approval gate representation mirroring ApprovalGate."""

    id: uuid.UUID
    project_id: uuid.UUID
    gate_type: str
    task_id: uuid.UUID | None = None
    status: str = "pending"
    feedback: str | None = None
    resolved_at: datetime | None = None
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))


def normalize_gate_type(gate_type: GateType | str) -> str:
    """Normalize and validate ``gate_type`` against supported ``GateType`` values."""
    raw = gate_type.value if isinstance(gate_type, GateType) else str(gate_type)
    normalized = raw.strip().lower()
    try:
        return GateType(normalized).value
    except ValueError as exc:
        raise ApprovalError(
            f"Unsupported approval gate type: {gate_type!r}.",
            code="INVALID_GATE_TYPE",
            context={"gate_type": str(gate_type)},
        ) from exc


class ApprovalManager:
    """Manages human approval gates with optional DB persistence, logs, and audit trail."""

    def __init__(
        self,
        *,
        audit_service: SecurityAuditService | None = None,
        log_repo: ExecutionLogRepository | None = None,
    ) -> None:
        self._audit_service = audit_service
        self._log_repo = log_repo or ExecutionLogRepository()
        self._memory_gates: dict[uuid.UUID, ApprovalGateRecord] = {}

    def _emit_gate_requested(
        self,
        session: Session | None,
        gate: ApprovalGate | ApprovalGateRecord,
    ) -> None:
        if session is not None:
            self._log_repo.append(
                session,
                project_id=gate.project_id,
                task_id=gate.task_id,
                agent_role="orchestrator",
                action=f"gate_requested:{gate.gate_type}",
                status="pending",
                details={"gate_id": str(gate.id), "gate_type": gate.gate_type},
            )
        if self._audit_service is not None:
            severity = (
                AuditSeverity.MEDIUM
                if gate.gate_type == GateType.HIGH_RISK.value
                else AuditSeverity.INFO
            )
            self._audit_service.record_event(
                event_type="approval_gate_requested",
                decision="require_approval",
                reason=f"Approval gate '{gate.gate_type}' requested.",
                actor="approval_manager",
                severity=severity,
                project_id=gate.project_id,
                task_id=gate.task_id,
                details={"gate_id": str(gate.id), "gate_type": gate.gate_type},
                session=session,
            )

    def _emit_gate_resolved(
        self,
        session: Session | None,
        gate: ApprovalGate | ApprovalGateRecord,
        *,
        approved: bool,
        feedback: str | None,
    ) -> None:
        if session is not None:
            self._log_repo.append(
                session,
                project_id=gate.project_id,
                task_id=gate.task_id,
                agent_role="human",
                action=f"gate_resolved:{gate.gate_type}",
                status=gate.status,
                details={
                    "gate_id": str(gate.id),
                    "gate_type": gate.gate_type,
                    "approved": approved,
                    "feedback": feedback,
                },
            )
        if self._audit_service is not None:
            self._audit_service.record_event(
                event_type="approval_gate_resolved",
                decision="allow" if approved else "deny",
                reason=feedback or f"Approval gate '{gate.gate_type}' {gate.status}.",
                actor="human",
                severity=AuditSeverity.INFO if approved else AuditSeverity.MEDIUM,
                project_id=gate.project_id,
                task_id=gate.task_id,
                details={
                    "gate_id": str(gate.id),
                    "gate_type": gate.gate_type,
                    "approved": approved,
                    "feedback": feedback,
                },
                session=session,
            )

    def request_gate(
        self,
        session: Session | None = None,
        *,
        project_id: uuid.UUID,
        gate_type: GateType | str,
        task_id: uuid.UUID | None = None,
    ) -> ApprovalGate | ApprovalGateRecord:
        normalized_type = normalize_gate_type(gate_type)
        gate: ApprovalGate | ApprovalGateRecord
        if session is not None:
            db_gate = ApprovalGate(
                project_id=project_id,
                task_id=task_id,
                gate_type=normalized_type,
                status="pending",
            )
            session.add(db_gate)
            session.flush()
            gate = db_gate
        else:
            record = ApprovalGateRecord(
                id=uuid.uuid4(),
                project_id=project_id,
                task_id=task_id,
                gate_type=normalized_type,
                status="pending",
            )
            self._memory_gates[record.id] = record
            gate = record

        self._emit_gate_requested(session, gate)
        return gate

    def ensure_pending_gate(
        self,
        session: Session | None = None,
        *,
        project_id: uuid.UUID,
        gate_type: GateType | str,
        task_id: uuid.UUID | None = None,
    ) -> ApprovalGate | ApprovalGateRecord:
        """Return an existing matching pending gate or create a new one idempotently."""
        normalized_type = normalize_gate_type(gate_type)
        for existing in self.list_pending(session, project_id=project_id):
            if existing.gate_type == normalized_type and existing.task_id == task_id:
                return existing
        return self.request_gate(
            session,
            project_id=project_id,
            gate_type=normalized_type,
            task_id=task_id,
        )

    def resolve_gate(
        self,
        session: Session | None = None,
        *,
        gate_id: uuid.UUID,
        approved: bool,
        feedback: str | None = None,
    ) -> ApprovalGate | ApprovalGateRecord:
        gate: ApprovalGate | ApprovalGateRecord | None
        if session is not None:
            gate = session.get(ApprovalGate, gate_id)
        else:
            gate = self._memory_gates.get(gate_id)

        if gate is None:
            raise ApprovalError(
                f"Approval gate {gate_id} not found.",
                code="GATE_NOT_FOUND",
                context={"gate_id": str(gate_id)},
            )
        if gate.status != "pending":
            raise ApprovalError(
                f"Approval gate {gate_id} is already {gate.status}.",
                code="GATE_ALREADY_RESOLVED",
                context={"gate_id": str(gate_id), "status": gate.status},
            )
        gate.status = "approved" if approved else "rejected"
        gate.feedback = feedback
        gate.resolved_at = datetime.now(UTC)
        if session is not None:
            session.flush()

        self._emit_gate_resolved(session, gate, approved=approved, feedback=feedback)
        return gate

    def get_gate(
        self,
        session: Session | None = None,
        gate_id: uuid.UUID | None = None,
    ) -> ApprovalGate | ApprovalGateRecord | None:
        if gate_id is None:
            raise ApprovalError("gate_id is required.", code="MISSING_GATE_ID")
        if session is not None:
            return session.get(ApprovalGate, gate_id)
        return self._memory_gates.get(gate_id)

    def is_gate_approved(
        self,
        session: Session | None = None,
        gate_id: uuid.UUID | None = None,
    ) -> bool:
        if gate_id is None:
            return False
        gate = self.get_gate(session, gate_id)
        return gate is not None and gate.status == "approved"

    def require_approved_gate(
        self,
        session: Session | None = None,
        gate_id: uuid.UUID | None = None,
        *,
        expected_gate_type: GateType | str | None = None,
    ) -> ApprovalGate | ApprovalGateRecord:
        """Validate that ``gate_id`` exists, matches ``expected_gate_type``, and is approved."""
        if gate_id is None:
            raise ApprovalError("Approval gate id is required.", code="MISSING_GATE_ID")
        gate = self.get_gate(session, gate_id)
        if gate is None:
            raise ApprovalError(
                f"Approval gate {gate_id} not found.",
                code="GATE_NOT_FOUND",
                context={"gate_id": str(gate_id)},
            )
        if expected_gate_type is not None:
            expected = normalize_gate_type(expected_gate_type)
            if gate.gate_type != expected:
                raise ApprovalError(
                    f"Expected gate type '{expected}', got '{gate.gate_type}'.",
                    code="GATE_TYPE_MISMATCH",
                    context={"expected": expected, "actual": gate.gate_type},
                )
        if gate.status != "approved":
            raise ApprovalError(
                f"Approval gate {gate_id} ({gate.gate_type}) is not approved "
                f"(status={gate.status}).",
                code="GATE_NOT_APPROVED",
                context={"gate_id": str(gate_id), "status": gate.status},
            )
        return gate

    def list_pending(
        self,
        session: Session | None = None,
        *,
        project_id: uuid.UUID,
    ) -> list[ApprovalGate | ApprovalGateRecord]:
        if session is not None:
            stmt = (
                select(ApprovalGate)
                .where(ApprovalGate.project_id == project_id, ApprovalGate.status == "pending")
                .order_by(ApprovalGate.created_at.asc())
            )
            return list(session.scalars(stmt))

        pending: list[ApprovalGate | ApprovalGateRecord] = [
            rec
            for rec in self._memory_gates.values()
            if rec.project_id == project_id and rec.status == "pending"
        ]
        return sorted(pending, key=lambda rec: rec.created_at)
