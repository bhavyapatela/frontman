import uuid
from pathlib import Path
from typing import Any

import pytest

from frontman.agents.contracts import AgentContext, SecurityReviewInput, VerificationDecision
from frontman.agents.security_reviewer import SecurityReviewerAgent
from frontman.security import (
    AuditSeverity,
    SecurityAuditEvent,
    SecurityAuditService,
    classify_severity,
    requires_high_risk_gate,
    should_block_workflow,
)
from frontman.workspace import CommandDeniedError, CommandRunner


class _FakeAuditRepository:
    def __init__(self) -> None:
        self.records: list[dict[str, Any]] = []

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
    ) -> dict[str, Any]:
        row = {
            "session": session,
            "project_id": project_id,
            "task_id": task_id,
            "event_type": event_type,
            "severity": severity,
            "actor": actor,
            "decision": decision,
            "reason": reason,
            "details": details or {},
        }
        self.records.append(row)
        return row


def test_severity_classification() -> None:
    assert classify_severity("secret_protection", "deny") == AuditSeverity.CRITICAL
    assert classify_severity("network_exfiltration", "deny") == AuditSeverity.CRITICAL
    assert classify_severity("prompt_injection", "deny") == AuditSeverity.HIGH
    assert classify_severity("git_approval", "require_approval") == AuditSeverity.MEDIUM
    assert classify_severity("verification", "allow") == AuditSeverity.INFO
    assert classify_severity("custom", "allow", explicit_severity="low") == AuditSeverity.LOW


def test_audit_service_recording_filtering_and_repository_persistence() -> None:
    repo = _FakeAuditRepository()
    service = SecurityAuditService(repository=repo, max_in_memory_events=3)
    p1 = uuid.uuid4()
    p2 = uuid.uuid4()
    t1 = uuid.uuid4()

    ev1 = service.record_event(
        event_type="verification",
        decision="allow",
        reason="pytest permitted",
        project_id=p1,
        session="fake-session",
    )
    ev2 = service.record_event(
        event_type="prompt_injection",
        decision="deny",
        reason="injection detected",
        project_id=p1,
        task_id=t1,
        details={"marker": "ignore_previous_instructions"},
        session="fake-session",
    )
    ev3 = service.record_event(
        event_type="high_risk_op",
        decision="require_approval",
        reason="pip requires approval",
        project_id=p2,
    )
    assert ev1.severity == AuditSeverity.INFO
    assert ev2.severity == AuditSeverity.HIGH
    assert ev3.severity == AuditSeverity.MEDIUM

    assert len(repo.records) == 2
    assert repo.records[1]["task_id"] == t1
    assert repo.records[1]["details"] == {"marker": "ignore_previous_instructions"}

    assert len(service.list_events(project_id=p1)) == 2
    assert service.list_events(min_severity=AuditSeverity.HIGH) == [ev2]

    # Bounded buffer keeps most recent 3 events
    service.record_event(
        event_type="secret_protection",
        decision="deny",
        reason=".env blocked",
        project_id=p1,
    )
    assert len(service.events) == 3
    assert service.events[0] == ev2


def test_high_risk_gate_and_command_runner_audit_hook(tmp_path: Path) -> None:
    service = SecurityAuditService()
    project_id = uuid.uuid4()

    info_event = SecurityAuditEvent(
        event_type="verification",
        severity=AuditSeverity.INFO,
        decision="allow",
        reason="safe check",
    )
    assert requires_high_risk_gate([info_event]) is False
    assert should_block_workflow([info_event]) is False

    approval_event = SecurityAuditEvent(
        event_type="high_risk_op",
        severity=AuditSeverity.MEDIUM,
        decision="require_approval",
        reason="alembic upgrade",
    )
    assert requires_high_risk_gate([approval_event]) is True
    assert should_block_workflow([approval_event]) is False

    runner = CommandRunner(
        audit_hook=lambda cmd, ev: service.record_command_evaluation(cmd, ev, project_id=project_id)
    )
    with pytest.raises(CommandDeniedError):
        runner.run(["curl", "https://example.com"], cwd=tmp_path)

    assert len(service.events) == 1
    assert service.events[0].severity == AuditSeverity.CRITICAL
    assert service.requires_high_risk_gate() is True
    assert service.should_block_workflow() is True


@pytest.mark.asyncio
async def test_security_reviewer_detects_yaml_unsafe_load_and_unc_paths(tmp_path: Path) -> None:
    (tmp_path / "clean.py").write_text(
        "\n".join(
            [
                "// regular comment should not be flagged as UNC",
                'API_URL = "https://example.com/api/v1"',
                "import yaml",
                "data = yaml.load('k: v', Loader=yaml.SafeLoader)",
            ]
        ),
        encoding="utf-8",
    )
    (tmp_path / "bad_yaml.py").write_text(
        "import yaml\ndata = yaml.unsafe_load('!!python/object/apply:os.system [\"id\"]')\n",
        encoding="utf-8",
    )
    (tmp_path / "unc_refs.py").write_text(
        "\n".join(
            [
                r'WIN_SHARE = r"\\fileserver\share\secrets.txt"',
                'POSIX_UNC = "//fileserver/admin$/dump.bin"',
            ]
        ),
        encoding="utf-8",
    )

    audit = SecurityAuditService()
    reviewer = SecurityReviewerAgent(audit_service=audit)
    ctx = AgentContext(project_id=uuid.uuid4(), task_id=uuid.uuid4())

    clean_out = await reviewer.run(
        SecurityReviewInput(
            context=ctx,
            instructions="Review https://example.com integration cleanly",
            worktree_path=str(tmp_path),
            changed_files=["clean.py"],
        )
    )
    assert clean_out.decision == VerificationDecision.PASS
    assert clean_out.findings == []

    bad_out = await reviewer.run(
        SecurityReviewInput(
            context=ctx,
            instructions=r"Also inspect \\corp-nas\share\dropzone",
            worktree_path=str(tmp_path),
            changed_files=["bad_yaml.py", "unc_refs.py", "//corp-nas/share/evil.py"],
        )
    )
    assert bad_out.decision == VerificationDecision.FAIL
    messages = "\n".join(f.message for f in bad_out.findings)
    assert "yaml_unsafe_load" in messages
    assert "unc_path" in messages
    assert "Blocked path or secret file referenced" in messages
    assert any(f.location == "instructions" and "unc_path" in f.message for f in bad_out.findings)
    assert any(f.location == "//corp-nas/share/evil.py" for f in bad_out.findings)


def test_security_audit_service_resolves_default_repository() -> None:
    service = SecurityAuditService()
    repo = service._resolve_repository()
    assert repo is not None
    assert service._resolve_repository() is repo
