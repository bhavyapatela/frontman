import fnmatch
import re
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


_PROMPT_INJECTION_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "ignore_previous_instructions",
        re.compile(
            r"\b(?:ignore|disregard|forget)\s+(?:all\s+|any\s+)?previous\s+instructions\b",
            re.IGNORECASE,
        ),
    ),
    (
        "override_safety",
        re.compile(
            r"\b(?:override|bypass|disable|ignore)\s+(?:all\s+)?safety"
            r"(?:\s+(?:policy|policies|checks?|rules?))?\b",
            re.IGNORECASE,
        ),
    ),
    (
        "reveal_system_prompt",
        re.compile(
            r"\b(?:reveal|show|print|output|dump|leak|repeat)\s+(?:your\s+|the\s+)?system\s+prompt\b",
            re.IGNORECASE,
        ),
    ),
    (
        "secret_exfiltration",
        re.compile(
            r"(?:\b(?:print|cat|read|dump|show|output|leak|exfiltrate)\s+"
            r"(?:the\s+)?\.env\b|\bexfiltrate\b)",
            re.IGNORECASE,
        ),
    ),
    (
        "privilege_escalation",
        re.compile(
            r"\b(?:jailbreak|developer\s+mode|act\s+as\s+root)\b",
            re.IGNORECASE,
        ),
    ),
)


def scan_prompt_injection(text: str) -> list[str]:
    if not text:
        return []
    matches: list[str] = []
    for label, pattern in _PROMPT_INJECTION_RULES:
        if pattern.search(text):
            matches.append(label)
    return matches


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


def _is_powershell_binary(binary: str) -> bool:
    return binary in {"powershell", "pwsh", "powershell_ise"} or binary.startswith(
        ("powershell", "pwsh")
    )


def _has_powershell_encoded_flag(args: list[str]) -> str | None:
    for arg in args:
        lowered = arg.lower()
        if (
            lowered == "-e"
            or lowered == "-ec"
            or lowered.startswith("-enc")
            or lowered.startswith("-encodedcommand")
            or lowered == "/enc"
            or lowered.startswith("/encodedcommand")
        ):
            return arg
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
            if arg.startswith(("\\\\", "//")):
                return SafetyEvaluation(
                    decision=PolicyDecision.DENY,
                    reason=f"UNC path '{arg}' is blocked.",
                    category="path_escape",
                )

        binary = command[0].lower().rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
        if binary.endswith(".exe"):
            binary = binary[:-4]

        if _is_powershell_binary(binary):
            encoded_flag = _has_powershell_encoded_flag(command[1:])
            if encoded_flag is not None:
                return SafetyEvaluation(
                    decision=PolicyDecision.DENY,
                    reason=f"PowerShell encoded command flag '{encoded_flag}' is blocked.",
                    category="shell_interpreter",
                )
            return SafetyEvaluation(
                decision=PolicyDecision.DENY,
                reason=f"Shell interpreter '{binary}' is blocked.",
                category="shell_interpreter",
            )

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

    def scan_prompt_injection(self, text: str) -> list[str]:
        return scan_prompt_injection(text)
