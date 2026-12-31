import uuid

import pytest

from frontman.orchestrator.approvals import (
    ApprovalError,
    ApprovalGateRecord,
    ApprovalManager,
    GateType,
)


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
