import re
from pathlib import Path

from frontman.agents.base import BaseAgent
from frontman.agents.contracts import (
    AgentRole,
    AgentStatus,
    SecurityReviewInput,
    SecurityReviewOutput,
    VerificationDecision,
    VerificationFinding,
)

__all__ = [
    "SecurityReviewInput",
    "SecurityReviewOutput",
    "SecurityReviewerAgent",
]

_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("groq_api_key", re.compile(r"gsk_[A-Za-z0-9]{20,}")),
    ("aws_access_key", re.compile(r"AKIA[0-9A-Z]{16}")),
    ("github_pat", re.compile(r"ghp_[A-Za-z0-9]{20,}")),
    ("github_fine_grained_pat", re.compile(r"github_pat_[A-Za-z0-9_]{20,}")),
    ("sk_secret_key", re.compile(r"\bsk-[A-Za-z0-9_-]{16,}")),
    (
        "private_key",
        re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP )?PRIVATE KEY-----"),
    ),
    ("bearer_token", re.compile(r"\bBearer\s+[A-Za-z0-9._-]{16,}", re.IGNORECASE)),
)

_UNSAFE_CALL_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("shell_true", re.compile(r"shell\s*=\s*True")),
    ("eval_call", re.compile(r"\beval\s*\(")),
    ("exec_call", re.compile(r"\bexec\s*\(")),
    ("pickle_loads", re.compile(r"\bpickle\.loads\s*\(")),
    ("os_system", re.compile(r"\bos\.system\s*\(")),
)

_YAML_LOAD_RE = re.compile(r"\byaml\.load\s*\(([^)]*)\)", re.DOTALL)


def _has_unsafe_yaml_load(text: str) -> bool:
    for match in _YAML_LOAD_RE.finditer(text):
        args_text = match.group(1)
        if "SafeLoader" not in args_text and "CSafeLoader" not in args_text:
            return True
    return False


class SecurityReviewerAgent(BaseAgent):
    def __init__(self) -> None:
        super().__init__(AgentRole.SECURITY_REVIEWER)

    async def run(self, agent_input: SecurityReviewInput) -> SecurityReviewOutput:
        started_at = self.start_timer()
        root = Path(agent_input.worktree_path)
        findings: list[VerificationFinding] = []

        for rel in agent_input.changed_files:
            target = root / rel
            if not target.is_file():
                continue
            text = target.read_text(encoding="utf-8", errors="replace")

            for label, pattern in _SECRET_PATTERNS:
                if pattern.search(text):
                    findings.append(
                        VerificationFinding(
                            severity="critical",
                            message=f"Potential hardcoded secret detected ({label}).",
                            location=rel,
                        )
                    )

            for label, pattern in _UNSAFE_CALL_PATTERNS:
                if pattern.search(text):
                    findings.append(
                        VerificationFinding(
                            severity="high",
                            message=f"Unsafe call pattern detected ({label}).",
                            location=rel,
                        )
                    )

            if _has_unsafe_yaml_load(text):
                findings.append(
                    VerificationFinding(
                        severity="high",
                        message="Unsafe call pattern detected (yaml.load without SafeLoader).",
                        location=rel,
                    )
                )

        has_blocking = any(f.severity in {"critical", "high"} for f in findings)
        return SecurityReviewOutput(
            status=AgentStatus.FAILED if has_blocking else AgentStatus.SUCCEEDED,
            metadata=self.build_metadata(started_at),
            decision=VerificationDecision.FAIL if has_blocking else VerificationDecision.PASS,
            findings=findings,
        )
