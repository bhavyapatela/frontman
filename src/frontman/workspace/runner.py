import os
import subprocess
from pathlib import Path

from pydantic import BaseModel

from frontman.workspace.safety import PolicyDecision, SafetyPolicy

_SAFE_ENV_KEYS = frozenset(
    {
        "PATH",
        "SYSTEMROOT",
        "WINDIR",
        "TEMP",
        "TMP",
        "HOME",
        "USERPROFILE",
        "VIRTUAL_ENV",
        "PYTHONPATH",
    }
)


class CommandExecutionError(Exception):
    pass


class CommandDeniedError(CommandExecutionError):
    pass


class ApprovalRequiredError(CommandExecutionError):
    pass


class CommandResult(BaseModel):
    command: list[str]
    returncode: int
    stdout: str
    stderr: str
    timed_out: bool = False


class CommandRunner:
    def __init__(
        self,
        policy: SafetyPolicy | None = None,
        default_timeout_seconds: float = 60.0,
    ) -> None:
        self._policy = policy or SafetyPolicy()
        self._default_timeout = default_timeout_seconds

    def _build_safe_env(self) -> dict[str, str]:
        return {k: v for k, v in os.environ.items() if k.upper() in _SAFE_ENV_KEYS}

    def run(
        self,
        command: list[str],
        *,
        cwd: Path,
        timeout_seconds: float | None = None,
        approved: bool = False,
    ) -> CommandResult:
        evaluation = self._policy.evaluate_command(command)
        if evaluation.decision == PolicyDecision.DENY:
            raise CommandDeniedError(evaluation.reason)
        if evaluation.decision == PolicyDecision.REQUIRE_APPROVAL and not approved:
            raise ApprovalRequiredError(evaluation.reason)

        timeout = timeout_seconds if timeout_seconds is not None else self._default_timeout
        try:
            proc = subprocess.run(
                command,
                cwd=str(cwd),
                env=self._build_safe_env(),
                capture_output=True,
                text=True,
                timeout=timeout,
                shell=False,
                check=False,
            )
            return CommandResult(
                command=command,
                returncode=proc.returncode,
                stdout=proc.stdout,
                stderr=proc.stderr,
                timed_out=False,
            )
        except subprocess.TimeoutExpired as exc:
            return CommandResult(
                command=command,
                returncode=-1,
                stdout=exc.stdout.decode("utf-8", errors="replace")
                if isinstance(exc.stdout, bytes)
                else (exc.stdout or ""),
                stderr=exc.stderr.decode("utf-8", errors="replace")
                if isinstance(exc.stderr, bytes)
                else (exc.stderr or ""),
                timed_out=True,
            )
