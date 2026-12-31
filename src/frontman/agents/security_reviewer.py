import re
from pathlib import Path

from frontman.agents.base import BaseAgent
from frontman.agents.contracts import (
    AgentError,
    AgentRole,
    AgentStatus,
    ErrorCategory,
    SecurityReviewInput,
    SecurityReviewOutput,
    VerificationDecision,
    VerificationFinding,
)
from frontman.security.audit import SecurityAuditService
from frontman.workspace.manager import WorkspaceBoundaryError, WorkspaceError, WorkspaceManager
from frontman.workspace.safety import scan_prompt_injection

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
    ("yaml_unsafe_load", re.compile(r"\byaml\.unsafe_load\s*\(")),
)

_PATH_TRAVERSAL_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("parent_dir_traversal", re.compile(r"""(?:^|["'\s/\\])\.\.[/\\]""")),
    ("dotenv_reference", re.compile(r"""(?:^|["'\s/\\])\.env(?:\.[A-Za-z0-9_.-]+)?\b""")),
    (
        "unc_path",
        re.compile(
            r"""(?:^|["'\s=,(])(?:\\{2,}[A-Za-z0-9._-]+\\+[A-Za-z0-9._$-]+|//[A-Za-z0-9._-]+/[A-Za-z0-9._$-]+)"""
        ),
    ),
)

_UNC_PATH_RE = _PATH_TRAVERSAL_PATTERNS[2][1]

_YAML_LOAD_RE = re.compile(r"\byaml\.load\s*\(([^)]*)\)", re.DOTALL)


def _has_unsafe_yaml_load(text: str) -> bool:
    for match in _YAML_LOAD_RE.finditer(text):
        args_text = match.group(1)
        if "SafeLoader" not in args_text and "CSafeLoader" not in args_text:
            return True
    return False


class SecurityReviewerAgent(BaseAgent):
    def __init__(
        self,
        audit_service: SecurityAuditService | None = None,
        *,
        workspace_manager: WorkspaceManager | None = None,
    ) -> None:
        super().__init__(AgentRole.SECURITY_REVIEWER)
        self._audit_service = audit_service
        self._workspace_manager = workspace_manager or WorkspaceManager()

    def _record_finding(
        self,
        findings: list[VerificationFinding],
        *,
        agent_input: SecurityReviewInput,
        event_type: str,
        severity: str,
        message: str,
        location: str | None,
    ) -> None:
        findings.append(
            VerificationFinding(
                severity=severity,
                message=message,
                location=location,
            )
        )
        if self._audit_service is not None:
            self._audit_service.record_event(
                event_type=event_type,
                decision="deny" if severity in {"critical", "high"} else "flag",
                reason=message,
                actor=AgentRole.SECURITY_REVIEWER.value,
                severity=severity,
                project_id=agent_input.context.project_id,
                task_id=agent_input.context.task_id,
                details={"location": location} if location is not None else {},
            )

    async def run(self, agent_input: SecurityReviewInput) -> SecurityReviewOutput:
        started_at = self.start_timer()
        root = Path(agent_input.worktree_path)
        findings: list[VerificationFinding] = []

        for marker in scan_prompt_injection(agent_input.instructions):
            self._record_finding(
                findings,
                agent_input=agent_input,
                event_type="prompt_injection",
                severity="high",
                message=f"Prompt injection marker detected in instructions: {marker}",
                location="instructions",
            )

        if _UNC_PATH_RE.search(agent_input.instructions):
            self._record_finding(
                findings,
                agent_input=agent_input,
                event_type="path_escape",
                severity="high",
                message="Potential path traversal or secret reference (unc_path).",
                location="instructions",
            )

        for rel in agent_input.changed_files:
            try:
                target = self._workspace_manager.resolve_path(root, rel)
            except WorkspaceBoundaryError as exc:
                self._record_finding(
                    findings,
                    agent_input=agent_input,
                    event_type="secret_protection",
                    severity="critical",
                    message=f"Blocked path or secret file referenced: {exc}",
                    location=rel,
                )
                continue
            except WorkspaceError:
                continue

            if not target.is_file():
                continue

            try:
                text = self._workspace_manager.read_file(root, rel)
            except WorkspaceBoundaryError as exc:
                self._record_finding(
                    findings,
                    agent_input=agent_input,
                    event_type="secret_protection",
                    severity="critical",
                    message=f"Blocked path or secret file referenced: {exc}",
                    location=rel,
                )
                continue
            except WorkspaceError:
                continue

            for label, pattern in _SECRET_PATTERNS:
                if pattern.search(text):
                    self._record_finding(
                        findings,
                        agent_input=agent_input,
                        event_type="secret_exposure",
                        severity="critical",
                        message=f"Potential hardcoded secret detected ({label}).",
                        location=rel,
                    )

            for label, pattern in _UNSAFE_CALL_PATTERNS:
                if pattern.search(text):
                    self._record_finding(
                        findings,
                        agent_input=agent_input,
                        event_type="unsafe_code",
                        severity="high",
                        message=f"Unsafe call pattern detected ({label}).",
                        location=rel,
                    )

            if _has_unsafe_yaml_load(text):
                self._record_finding(
                    findings,
                    agent_input=agent_input,
                    event_type="unsafe_code",
                    severity="high",
                    message="Unsafe call pattern detected (yaml.load without SafeLoader).",
                    location=rel,
                )

            for label, pattern in _PATH_TRAVERSAL_PATTERNS:
                if pattern.search(text):
                    self._record_finding(
                        findings,
                        agent_input=agent_input,
                        event_type="path_escape",
                        severity="high",
                        message=f"Potential path traversal or secret reference ({label}).",
                        location=rel,
                    )

            for marker in scan_prompt_injection(text):
                self._record_finding(
                    findings,
                    agent_input=agent_input,
                    event_type="prompt_injection",
                    severity="high",
                    message=f"Prompt injection marker detected in file: {marker}",
                    location=rel,
                )

        has_blocking = any(f.severity in {"critical", "high"} for f in findings)
        errors = (
            [
                AgentError(
                    category=ErrorCategory.VERIFICATION_FAILURE,
                    message=f"Security review failed with {len(findings)} finding(s).",
                    recoverable=False,
                    details={"finding_count": len(findings)},
                )
            ]
            if has_blocking
            else []
        )
        return SecurityReviewOutput(
            status=AgentStatus.FAILED if has_blocking else AgentStatus.SUCCEEDED,
            metadata=self.build_metadata(started_at),
            errors=errors,
            decision=VerificationDecision.FAIL if has_blocking else VerificationDecision.PASS,
            findings=findings,
        )
