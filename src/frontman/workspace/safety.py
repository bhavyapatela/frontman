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
_FORCE_FLAG_GIT_SUBCOMMANDS = frozenset({"branch", "checkout", "switch", "merge", "commit"})
_ALLOWED_BINARIES = frozenset({"pytest", "ruff", "mypy", "python", "python3"})
_ALLOWED_PYTHON_MODULES = frozenset({"pytest", "ruff", "mypy"})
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


def _evaluate_git_command(command: list[str]) -> SafetyEvaluation:
    sub = command[1].lower() if len(command) > 1 else ""
    if sub in _DENIED_GIT_SUBCOMMANDS:
        return SafetyEvaluation(
            decision=PolicyDecision.DENY,
            reason=f"Git subcommand '{sub}' is blocked.",
            category="git_restriction",
        )

    skip_next = False
    for arg in command[2:]:
        if skip_next:
            skip_next = False
            continue
        if arg in {"-m", "--message", "-F", "--file"}:
            skip_next = True
            continue
        if arg == "--":
            break
        if arg in {"--amend", "--force", "--force-with-lease"}:
            return SafetyEvaluation(
                decision=PolicyDecision.DENY,
                reason=f"Destructive git flag '{arg}' is blocked.",
                category="git_destructive_flag",
            )
        if arg.startswith("-") and not arg.startswith("--"):
            short_flags = arg[1:]
            if "D" in short_flags:
                return SafetyEvaluation(
                    decision=PolicyDecision.DENY,
                    reason=f"Destructive git flag '{arg}' is blocked.",
                    category="git_destructive_flag",
                )
            if "f" in short_flags and sub in _FORCE_FLAG_GIT_SUBCOMMANDS:
                return SafetyEvaluation(
                    decision=PolicyDecision.DENY,
                    reason=f"Force flag '{arg}' on 'git {sub}' is blocked.",
                    category="git_destructive_flag",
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


def _evaluate_python_command(binary: str, command: list[str]) -> SafetyEvaluation:
    args = command[1:]
    idx = 0
    while idx < len(args):
        arg = args[idx]
        if arg == "--":
            break
        if arg in {"-c", "--command"} or (
            arg.startswith("-") and not arg.startswith("--") and "c" in arg[1:]
        ):
            return SafetyEvaluation(
                decision=PolicyDecision.DENY,
                reason=f"Inline Python execution flag '{arg}' is blocked.",
                category="python_restricted",
            )
        if arg == "-m" or (arg.startswith("-m") and len(arg) > 2):
            module = arg[2:] if len(arg) > 2 else (args[idx + 1] if idx + 1 < len(args) else "")
            module_lower = module.lower()
            if module_lower in _ALLOWED_PYTHON_MODULES:
                return SafetyEvaluation(
                    decision=PolicyDecision.ALLOW,
                    reason=f"Python verification module '{module_lower}' is permitted.",
                    category="verification",
                )
            if module_lower in _APPROVAL_BINARIES:
                return SafetyEvaluation(
                    decision=PolicyDecision.REQUIRE_APPROVAL,
                    reason=f"Python module '{module_lower}' requires human approval.",
                    category="high_risk_op",
                )
            return SafetyEvaluation(
                decision=PolicyDecision.DENY,
                reason=f"Python module '{module or '<missing>'}' is blocked.",
                category="python_restricted",
            )
        if not arg.startswith("-"):
            # Script path reached; stop scanning interpreter flags
            break
        idx += 1

    return SafetyEvaluation(
        decision=PolicyDecision.ALLOW,
        reason=f"Verification/Python command '{binary}' is permitted.",
        category="verification",
    )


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
            return _evaluate_git_command(command)

        if binary in {"python", "python3"}:
            return _evaluate_python_command(binary, command)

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
