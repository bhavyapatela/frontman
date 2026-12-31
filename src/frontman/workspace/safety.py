import fnmatch
from enum import StrEnum

from pydantic import BaseModel


class PolicyDecision(StrEnum):
    ALLOW = "allow"
    REQUIRE_APPROVAL = "require_approval"
    DENY = "deny"


class SafetyEvaluation(BaseModel):
    decision: PolicyDecision
    reason: str
    category: str


_ALLOWED_GIT_SUBCOMMANDS = frozenset(
    {"status", "diff", "add", "commit", "log", "rev-parse", "branch"}
)
_APPROVAL_GIT_SUBCOMMANDS = frozenset({"merge", "checkout", "switch"})
_DENIED_GIT_SUBCOMMANDS = frozenset({"push", "reset", "clean", "rebase"})
_ALLOWED_BINARIES = frozenset({"pytest", "ruff", "mypy", "python", "python3"})
_APPROVAL_BINARIES = frozenset({"alembic", "pip", "pip3", "uv", "npm", "pnpm"})
_NETWORK_EXFIL_BINARIES = frozenset(
    {"curl", "wget", "nc", "ncat", "ssh", "scp", "ftp", "iwr", "invoke-webrequest"}
)
_DENIED_BINARIES = frozenset({"rm", "rmdir", "del", "erase", "format", "shutdown", "reboot"})
_SECRET_PATTERNS: tuple[str, ...] = (
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
    "id_rsa",
    "id_ed25519",
    "secrets.*",
)
_SHELL_INTERPRETERS = frozenset(
    {"sh", "bash", "cmd", "powershell", "pwsh", "zsh", "fish", "ksh", "dash"}
)
_SHELL_METACHARACTERS: tuple[str, ...] = (
    ";",
    "&&",
    "||",
    "|",
    "`",
    "$(",
    ">",
    "<",
    "\n",
    "\r",
    "\x00",
)


def _contains_secret_pattern(arg: str) -> str | None:
    lowered = arg.lower()
    if ".env" in lowered:
        # Check whether .env appears as a segment or .env* filename
        for token in lowered.replace("=", "/").replace("\\", "/").split("/"):
            if token == ".env" or fnmatch.fnmatch(token, ".env.*"):
                return token
        return ".env"
    for part in lowered.replace("=", "/").replace("\\", "/").split("/"):
        if not part:
            continue
        if any(fnmatch.fnmatch(part, pattern) for pattern in _SECRET_PATTERNS):
            return part
    return None


class SafetyPolicy:
    def evaluate_command(self, command: list[str]) -> SafetyEvaluation:
        if not command or not command[0].strip():
            return SafetyEvaluation(
                decision=PolicyDecision.DENY,
                reason="Empty command is not permitted.",
                category="invalid",
            )

        for arg in command:
            for meta in _SHELL_METACHARACTERS:
                if meta in arg:
                    return SafetyEvaluation(
                        decision=PolicyDecision.DENY,
                        reason=f"Shell metacharacter '{meta}' is not permitted in arguments.",
                        category="shell_injection",
                    )
            secret_match = _contains_secret_pattern(arg)
            if secret_match is not None:
                return SafetyEvaluation(
                    decision=PolicyDecision.DENY,
                    reason=f"Access to secret file pattern '{secret_match}' is blocked.",
                    category="secret_protection",
                )

        binary = command[0].lower().rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
        if binary.endswith(".exe"):
            binary = binary[:-4]

        if binary in _SHELL_INTERPRETERS:
            return SafetyEvaluation(
                decision=PolicyDecision.DENY,
                reason=f"Shell interpreter '{binary}' is blocked.",
                category="shell_interpreter",
            )

        if binary in _NETWORK_EXFIL_BINARIES:
            return SafetyEvaluation(
                decision=PolicyDecision.DENY,
                reason=f"Network exfiltration binary '{binary}' is blocked.",
                category="network_exfiltration",
            )

        if binary in _DENIED_BINARIES:
            return SafetyEvaluation(
                decision=PolicyDecision.DENY,
                reason=f"Destructive binary '{binary}' is blocked.",
                category="destructive_op",
            )

        if binary == "git":
            sub = command[1].lower() if len(command) > 1 else ""
            if sub in _DENIED_GIT_SUBCOMMANDS:
                return SafetyEvaluation(
                    decision=PolicyDecision.DENY,
                    reason=f"Git subcommand '{sub}' is blocked.",
                    category="git_restriction",
                )
            if sub in _APPROVAL_GIT_SUBCOMMANDS:
                return SafetyEvaluation(
                    decision=PolicyDecision.REQUIRE_APPROVAL,
                    reason=f"Git subcommand '{sub}' requires approval.",
                    category="git_approval",
                )
            if sub in _ALLOWED_GIT_SUBCOMMANDS:
                return SafetyEvaluation(
                    decision=PolicyDecision.ALLOW,
                    reason=f"Git subcommand '{sub}' is permitted.",
                    category="git_read_or_local",
                )
            return SafetyEvaluation(
                decision=PolicyDecision.DENY,
                reason=f"Unknown git subcommand '{sub}' denied by default.",
                category="git_unknown",
            )

        if binary in _APPROVAL_BINARIES:
            return SafetyEvaluation(
                decision=PolicyDecision.REQUIRE_APPROVAL,
                reason=f"Command '{binary}' requires human approval.",
                category="high_risk_op",
            )

        if binary in _ALLOWED_BINARIES:
            return SafetyEvaluation(
                decision=PolicyDecision.ALLOW,
                reason=f"Verification/Python command '{binary}' is permitted.",
                category="verification",
            )

        return SafetyEvaluation(
            decision=PolicyDecision.DENY,
            reason=f"Unrecognized command '{binary}' denied by default.",
            category="unknown_command",
        )
