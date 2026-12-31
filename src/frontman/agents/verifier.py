from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from frontman.agents.contracts import (
    AgentExecutionMetadata,
    AgentRole,
    AgentStatus,
    ArtifactReference,
    ArtifactType,
    VerificationDecision,
    VerificationFinding,
    VerifierInput,
    VerifierOutput,
)
from frontman.verification.runner import VerificationRunner


class VerifierAgent:
    def __init__(self, runner: VerificationRunner | None = None) -> None:
        self._runner = runner or VerificationRunner()

    async def run(self, agent_input: VerifierInput) -> VerifierOutput:
        started_at = datetime.now(UTC)
        report = self._runner.run(Path(agent_input.worktree_path))
        evidence_ref = ArtifactReference(
            artifact_id=uuid4(),
            artifact_type=ArtifactType.VERIFICATION_EVIDENCE,
            version=1,
            checksum=report.evidence_checksum,
            summary=report.evidence_summary,
        )
        failed_checks = [c.name for c in report.checks if c.status == "failed"]
        findings = [
            VerificationFinding(
                severity="error" if c.status == "failed" else "info",
                message=f"{c.name}: {c.status}",
            )
            for c in report.checks
        ]
        status = (
            AgentStatus.SUCCEEDED
            if report.decision == VerificationDecision.PASS
            else AgentStatus.FAILED
        )
        return VerifierOutput(
            status=status,
            metadata=AgentExecutionMetadata(
                agent_role=AgentRole.VERIFIER,
                started_at=started_at,
                completed_at=datetime.now(UTC),
            ),
            decision=report.decision,
            evidence_refs=[evidence_ref],
            failed_checks=failed_checks,
            findings=findings,
        )
