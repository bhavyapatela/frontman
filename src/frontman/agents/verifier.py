from pathlib import Path
from uuid import uuid4

from frontman.agents.base import BaseAgent
from frontman.agents.contracts import (
    AcceptanceCriterion,
    AgentError,
    AgentRole,
    AgentStatus,
    ArtifactReference,
    ArtifactType,
    ErrorCategory,
    VerificationDecision,
    VerificationFinding,
    VerifierInput,
    VerifierOutput,
)
from frontman.verification.runner import CheckResult, VerificationRunner


def _finding_for_check(check: CheckResult) -> VerificationFinding:
    if check.status == "failed":
        detail = check.output.strip().splitlines()[0] if check.output.strip() else ""
        message = f"{check.name}: failed" + (f" ({detail[:180]})" if detail else "")
        return VerificationFinding(severity="error", message=message)
    if check.status == "missing":
        return VerificationFinding(
            severity="warning",
            message=f"{check.name}: missing verification capability",
        )
    return VerificationFinding(severity="info", message=f"{check.name}: {check.status}")


class VerifierAgent(BaseAgent):
    def __init__(self, runner: VerificationRunner | None = None) -> None:
        super().__init__(AgentRole.VERIFIER)
        self._runner = runner or VerificationRunner()

    async def run(self, agent_input: VerifierInput) -> VerifierOutput:
        started_at = self.start_timer()
        try:
            report = self._runner.run(Path(agent_input.worktree_path))
        except Exception as exc:
            err = AgentError(
                category=ErrorCategory.VERIFICATION_FAILURE,
                message=str(exc) or "Verification runner failed.",
                recoverable=False,
            )
            return VerifierOutput(
                status=AgentStatus.FAILED,
                metadata=self.build_metadata(started_at),
                errors=[err],
                decision=VerificationDecision.FAIL,
                criteria_evaluation=[
                    AcceptanceCriterion(id=c.id, description=c.description, verified=False)
                    for c in agent_input.acceptance_criteria
                ],
                findings=[VerificationFinding(severity="error", message=err.message)],
                recommendations=["Resolve verification runner execution error and re-run."],
            )

        evidence_ref = ArtifactReference(
            artifact_id=uuid4(),
            artifact_type=ArtifactType.VERIFICATION_EVIDENCE,
            version=1,
            checksum=report.evidence_checksum,
            summary=report.evidence_summary,
        )
        failed_checks = [c.name for c in report.checks if c.status == "failed"]
        findings = [_finding_for_check(c) for c in report.checks]

        passed = report.decision == VerificationDecision.PASS
        criteria_evaluation = [
            AcceptanceCriterion(
                id=criterion.id,
                description=criterion.description,
                verified=passed,
            )
            for criterion in agent_input.acceptance_criteria
        ]

        recommendations: list[str] = []
        if failed_checks:
            recommendations.append(f"Fix failing verification checks: {', '.join(failed_checks)}.")
        for missing in report.missing_capabilities:
            recommendations.append(f"Address missing verification capability: {missing}.")
        if report.decision == VerificationDecision.INCONCLUSIVE and not recommendations:
            recommendations.append("Add executable tests, linter, or typechecker configuration.")

        errors: list[AgentError] = []
        if report.decision == VerificationDecision.BLOCKED:
            status = AgentStatus.BLOCKED
        elif passed:
            status = AgentStatus.SUCCEEDED
        else:
            status = AgentStatus.FAILED
            errors.append(
                AgentError(
                    category=ErrorCategory.VERIFICATION_FAILURE,
                    message=f"Verification ended with decision {report.decision.value}: "
                    f"{report.evidence_summary}",
                    recoverable=True,
                    details={
                        "failed_checks": failed_checks,
                        "missing_capabilities": report.missing_capabilities,
                    },
                )
            )

        return VerifierOutput(
            status=status,
            metadata=self.build_metadata(started_at),
            errors=errors,
            decision=report.decision,
            criteria_evaluation=criteria_evaluation,
            evidence_refs=[evidence_ref],
            failed_checks=failed_checks,
            findings=findings,
            recommendations=recommendations,
        )
