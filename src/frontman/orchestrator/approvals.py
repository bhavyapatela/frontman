import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum

from sqlalchemy import select
from sqlalchemy.orm import Session

from frontman.core.errors import ApprovalWorkflowError
from frontman.db.models import ApprovalGate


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
    """Manages human approval gates with optional DB persistence and in-memory fallback."""

    def __init__(self) -> None:
        self._memory_gates: dict[uuid.UUID, ApprovalGateRecord] = {}

    def request_gate(
        self,
        session: Session | None = None,
        *,
        project_id: uuid.UUID,
        gate_type: GateType | str,
        task_id: uuid.UUID | None = None,
    ) -> ApprovalGate | ApprovalGateRecord:
        normalized_type = normalize_gate_type(gate_type)
        if session is not None:
            gate = ApprovalGate(
                project_id=project_id,
                task_id=task_id,
                gate_type=normalized_type,
                status="pending",
            )
            session.add(gate)
            session.flush()
            return gate

        record = ApprovalGateRecord(
            id=uuid.uuid4(),
            project_id=project_id,
            task_id=task_id,
            gate_type=normalized_type,
            status="pending",
        )
        self._memory_gates[record.id] = record
        return record

    def resolve_gate(
        self,
        session: Session | None = None,
        *,
        gate_id: uuid.UUID,
        approved: bool,
        feedback: str | None = None,
    ) -> ApprovalGate | ApprovalGateRecord:
        if session is not None:
            gate = session.get(ApprovalGate, gate_id)
            if gate is None:
                raise ApprovalError(f"Approval gate {gate_id} not found.")
            if gate.status != "pending":
                raise ApprovalError(f"Approval gate {gate_id} is already {gate.status}.")
            gate.status = "approved" if approved else "rejected"
            gate.feedback = feedback
            gate.resolved_at = datetime.now(UTC)
            session.flush()
            return gate

        record = self._memory_gates.get(gate_id)
        if record is None:
            raise ApprovalError(f"Approval gate {gate_id} not found.")
        if record.status != "pending":
            raise ApprovalError(f"Approval gate {gate_id} is already {record.status}.")
        record.status = "approved" if approved else "rejected"
        record.feedback = feedback
        record.resolved_at = datetime.now(UTC)
        return record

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
