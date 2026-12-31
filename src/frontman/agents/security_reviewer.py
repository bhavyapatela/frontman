import re
from datetime import UTC, datetime
from pathlib import Path

from frontman.agents.contracts import (
    AgentExecutionMetadata,
    AgentInput,
    AgentOutput,
    AgentRole,
    AgentStatus,
    VerificationDecision,
    VerificationFinding,
)

_SECRET_PATTERNS = (
    re.compile(r"gsk_[A-Za-z0-9]{20,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"-----BEGIN (RSA |EC |OPENSSH )?PRIVATE KEY-----"),
)
_UNSAFE_CALL_PATTERNS = (
    re.compile(r"shell\s*=\s*True"),
    re.compile(r"eval\s*\("),
)


class SecurityReviewInput(AgentInput):
    worktree_path: str
    changed_files: list[str]


class SecurityReviewOutput(AgentOutput):
    decision: VerificationDecision
    findings: list[VerificationFinding]


class SecurityReviewerAgent:
    async def run(self, agent_input: SecurityReviewInput) -> SecurityReviewOutput:
        started_at = datetime.now(UTC)
        root = Path(agent_input.worktree_path)
        findings: list[VerificationFinding] = []

        for rel in agent_input.changed_files:
            target = root / rel
            if not target.is_file():
                continue
            text = target.read_text(encoding="utf-8", errors="replace")
            for pattern in _SECRET_PATTERNS:
                if pattern.search(text):
                    findings.append(
                        VerificationFinding(
                            severity="critical",
                            message="Potential hardcoded secret detected.",
                            location=rel,
                        )
                    )
            for pattern in _UNSAFE_CALL_PATTERNS:
                if pattern.search(text):
                    findings.append(
                        VerificationFinding(
                            severity="high",
                            message=f"Unsafe pattern detected: {pattern.pattern}",
                            location=rel,
                        )
                    )

        has_critical = any(f.severity in {"critical", "high"} for f in findings)
        return SecurityReviewOutput(
            status=AgentStatus.FAILED if has_critical else AgentStatus.SUCCEEDED,
            metadata=AgentExecutionMetadata(
                agent_role=AgentRole.VERIFIER,
                started_at=started_at,
                completed_at=datetime.now(UTC),
            ),
            decision=VerificationDecision.FAIL if has_critical else VerificationDecision.PASS,
            findings=findings,
        )
