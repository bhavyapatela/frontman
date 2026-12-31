import uuid
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from frontman.db.models import ApprovalGate


class ApprovalError(Exception):
    pass


class ApprovalManager:
    def request_gate(
        self,
        session: Session,
        *,
        project_id: uuid.UUID,
        gate_type: str,
        task_id: uuid.UUID | None = None,
    ) -> ApprovalGate:
        gate = ApprovalGate(
            project_id=project_id,
            task_id=task_id,
            gate_type=gate_type,
            status="pending",
        )
        session.add(gate)
        session.flush()
        return gate

    def resolve_gate(
        self,
        session: Session,
        *,
        gate_id: uuid.UUID,
        approved: bool,
        feedback: str | None = None,
    ) -> ApprovalGate:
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

    def list_pending(self, session: Session, *, project_id: uuid.UUID) -> list[ApprovalGate]:
        stmt = (
            select(ApprovalGate)
            .where(ApprovalGate.project_id == project_id, ApprovalGate.status == "pending")
            .order_by(ApprovalGate.created_at.asc())
        )
        return list(session.scalars(stmt))
