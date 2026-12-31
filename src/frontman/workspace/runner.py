import os
import subprocess
import sys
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

    def _terminate_process_tree(self, proc: subprocess.Popen[str]) -> None:
        if sys.platform == "win32":
            try:
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                    capture_output=True,
                    text=True,
                    shell=False,
                    check=False,
                    timeout=5,
                )
            except Exception:
                pass
        try:
            proc.kill()
        except OSError:
            pass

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
            proc = subprocess.Popen(
                command,
                cwd=str(cwd),
                env=self._build_safe_env(),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                shell=False,
            )
        except OSError as exc:
            raise CommandExecutionError(f"Failed to execute command '{command[0]}': {exc}") from exc

        try:
            stdout, stderr = proc.communicate(timeout=timeout)
            return CommandResult(
                command=command,
                returncode=proc.returncode if proc.returncode is not None else 0,
                stdout=stdout,
                stderr=stderr,
                timed_out=False,
            )
        except subprocess.TimeoutExpired:
            self._terminate_process_tree(proc)
            try:
                out, err = proc.communicate(timeout=2)
            except Exception:
                out, err = "", ""
            return CommandResult(
                command=command,
                returncode=-1,
                stdout=out or "",
                stderr=err or "",
                timed_out=True,
            )
