import uuid
from unittest.mock import MagicMock

import pytest
from sqlalchemy.orm import Session

from frontman.db.models import ApprovalGate
from frontman.db.repositories import ExecutionLogRepository
from frontman.orchestrator.approvals import (
    ApprovalError,
    ApprovalGateRecord,
    ApprovalManager,
    GateType,
)
from frontman.security.audit import AuditSeverity, SecurityAuditService


def test_gate_types_and_idempotent_ensure_pending_gate() -> None:
    manager = ApprovalManager()
    project_id = uuid.uuid4()
    task_id = uuid.uuid4()

    assert {g.value for g in GateType} == {
        "spec_arch",
        "task_plan",
        "high_risk",
        "final_delivery",
    }

    with pytest.raises(ApprovalError) as exc_invalid:
        manager.request_gate(project_id=project_id, gate_type="invalid_gate")
    assert exc_invalid.value.code == "INVALID_GATE_TYPE"

    g1 = manager.ensure_pending_gate(project_id=project_id, gate_type=GateType.SPEC_ARCH)
    g2 = manager.ensure_pending_gate(project_id=project_id, gate_type="spec_arch")
    assert isinstance(g1, ApprovalGateRecord)
    assert g1.id == g2.id

    g_hr = manager.ensure_pending_gate(
        project_id=project_id,
        gate_type=GateType.HIGH_RISK,
        task_id=task_id,
    )
    assert g_hr.id != g1.id
    assert len(manager.list_pending(project_id=project_id)) == 2


def test_resolve_gate_and_approval_guards() -> None:
    manager = ApprovalManager()
    project_id = uuid.uuid4()

    gate = manager.request_gate(project_id=project_id, gate_type=GateType.TASK_PLAN)
    assert manager.is_gate_approved(gate_id=gate.id) is False

    with pytest.raises(ApprovalError) as exc_pending:
        manager.require_approved_gate(gate_id=gate.id, expected_gate_type=GateType.TASK_PLAN)
    assert exc_pending.value.code == "GATE_NOT_APPROVED"

    resolved = manager.resolve_gate(gate_id=gate.id, approved=True, feedback="Looks solid")
    assert resolved.status == "approved"
    assert resolved.feedback == "Looks solid"
    assert manager.is_gate_approved(gate_id=gate.id) is True

    verified = manager.require_approved_gate(
        gate_id=gate.id,
        expected_gate_type=GateType.TASK_PLAN,
    )
    assert verified.id == gate.id

    with pytest.raises(ApprovalError) as exc_mismatch:
        manager.require_approved_gate(gate_id=gate.id, expected_gate_type=GateType.FINAL_DELIVERY)
    assert exc_mismatch.value.code == "GATE_TYPE_MISMATCH"

    with pytest.raises(ApprovalError) as exc_double:
        manager.resolve_gate(gate_id=gate.id, approved=False)
    assert exc_double.value.code == "GATE_ALREADY_RESOLVED"

    with pytest.raises(ApprovalError) as exc_missing:
        manager.resolve_gate(gate_id=uuid.uuid4(), approved=True)
    assert exc_missing.value.code == "GATE_NOT_FOUND"


def test_approval_manager_emits_execution_logs_and_security_audit_events() -> None:
    project_id = uuid.uuid4()
    task_id = uuid.uuid4()
    gate_id = uuid.uuid4()

    mock_session = MagicMock(spec=Session)
    mock_log_repo = MagicMock(spec=ExecutionLogRepository)
    audit_repo = MagicMock()
    audit_service = SecurityAuditService(repository=audit_repo)

    persisted_gate = ApprovalGate(
        id=gate_id,
        project_id=project_id,
        task_id=task_id,
        gate_type=GateType.HIGH_RISK.value,
        status="pending",
    )

    def _add(obj: object) -> None:
        if isinstance(obj, ApprovalGate):
            obj.id = gate_id

    mock_session.add.side_effect = _add
    mock_session.get.return_value = persisted_gate

    manager = ApprovalManager(audit_service=audit_service, log_repo=mock_log_repo)

    requested = manager.request_gate(
        mock_session,
        project_id=project_id,
        gate_type=GateType.HIGH_RISK,
        task_id=task_id,
    )
    assert requested.id == gate_id
    assert len(audit_service.events) == 1
    assert audit_service.events[0].event_type == "approval_gate_requested"
    assert audit_service.events[0].severity == AuditSeverity.MEDIUM
    assert audit_service.events[0].decision == "require_approval"
    assert audit_repo.record.call_count == 1
    mock_log_repo.append.assert_called_once()

    resolved = manager.resolve_gate(
        mock_session,
        gate_id=gate_id,
        approved=False,
        feedback="Unsafe migration script",
    )
    assert resolved.status == "rejected"
    assert len(audit_service.events) == 2
    assert audit_service.events[1].event_type == "approval_gate_resolved"
    assert audit_service.events[1].decision == "deny"
    assert audit_service.events[1].severity == AuditSeverity.MEDIUM
    assert audit_repo.record.call_count == 2
    assert mock_log_repo.append.call_count == 2
