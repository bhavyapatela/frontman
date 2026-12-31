import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

from pydantic import BaseModel

from frontman.workspace.runner import (
    _SAFE_ENV_KEYS,
    _TRUNCATION_MARKER,
    DEFAULT_MAX_OUTPUT_CHARS,
    ApprovalRequiredError,
    CommandDeniedError,
    CommandExecutionError,
    CommandResult,
)
from frontman.workspace.safety import PolicyDecision, SafetyEvaluation, SafetyPolicy

DEFAULT_ALLOWED_DOCKER_IMAGES: tuple[str, ...] = (
    "python:3.11-slim",
    "python:3.12-slim",
)


class DockerIsolationConfig(BaseModel):
    enabled: bool = False
    image: str = "python:3.11-slim"
    allowed_images: tuple[str, ...] = DEFAULT_ALLOWED_DOCKER_IMAGES
    network_mode: str = "none"
    memory_limit: str = "512m"
    cpu_limit: str = "1.0"
    timeout_seconds: float = 60.0
    max_output_chars: int = DEFAULT_MAX_OUTPUT_CHARS
    read_only_root: bool = False


def validate_docker_config(config: DockerIsolationConfig) -> None:
    if not config.image.strip() or config.image not in config.allowed_images:
        raise CommandExecutionError(f"Docker image '{config.image}' is not in allowed_images.")
    if config.network_mode != "none":
        raise CommandExecutionError(
            f"Docker network_mode '{config.network_mode}' is disallowed; must be 'none'."
        )
    if config.max_output_chars <= 0:
        raise CommandExecutionError("max_output_chars must be a positive integer.")


def build_docker_run_args(
    config: DockerIsolationConfig,
    command: list[str],
    worktree_path: Path,
    *,
    docker_binary: str = "docker",
) -> list[str]:
    validate_docker_config(config)
    resolved_worktree = worktree_path.resolve()
    args = [
        docker_binary,
        "run",
        "--rm",
        "--network",
        config.network_mode,
        "-v",
        f"{resolved_worktree}:/workspace:rw",
        "-w",
        "/workspace",
        "--memory",
        config.memory_limit,
        "--cpus",
        config.cpu_limit,
    ]
    if config.read_only_root:
        args.append("--read-only")
    args.append(config.image)
    args.extend(command)
    return args


class DockerIsolationRunner:
    def __init__(
        self,
        config: DockerIsolationConfig | None = None,
        policy: SafetyPolicy | None = None,
        docker_binary: str = "docker",
        audit_hook: Callable[[list[str], SafetyEvaluation], None] | None = None,
    ) -> None:
        self._config = config or DockerIsolationConfig()
        self._policy = policy or SafetyPolicy()
        self._docker_binary = docker_binary
        self._audit_hook = audit_hook

    @property
    def config(self) -> DockerIsolationConfig:
        return self._config

    def _build_safe_env(self) -> dict[str, str]:
        return {k: v for k, v in os.environ.items() if k.upper() in _SAFE_ENV_KEYS}

    def _truncate_output(self, text: str) -> str:
        limit = self._config.max_output_chars
        if len(text) <= limit:
            return text
        if limit <= len(_TRUNCATION_MARKER):
            return text[:limit]
        return text[: limit - len(_TRUNCATION_MARKER)] + _TRUNCATION_MARKER

    def is_available(self) -> bool:
        if shutil.which(self._docker_binary) is None:
            return False
        try:
            proc = subprocess.run(
                [self._docker_binary, "info"],
                capture_output=True,
                text=True,
                shell=False,
                check=False,
                timeout=5,
            )
        except (OSError, subprocess.SubprocessError):
            return False
        return proc.returncode == 0

    def build_docker_command(self, command: list[str], worktree_path: Path) -> list[str]:
        if not worktree_path.is_dir():
            raise CommandExecutionError(f"Worktree path does not exist: {worktree_path}")
        return build_docker_run_args(
            self._config,
            command,
            worktree_path,
            docker_binary=self._docker_binary,
        )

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
        worktree_path: Path,
        timeout_seconds: float | None = None,
        approved: bool = False,
    ) -> CommandResult:
        evaluation = self._policy.evaluate_command(command)
        if self._audit_hook is not None:
            self._audit_hook(list(command), evaluation)
        if evaluation.decision == PolicyDecision.DENY:
            raise CommandDeniedError(evaluation.reason)
        if evaluation.decision == PolicyDecision.REQUIRE_APPROVAL and not approved:
            raise ApprovalRequiredError(evaluation.reason)

        if not self._config.enabled:
            raise CommandExecutionError(
                "Docker isolation is disabled; enable DockerIsolationConfig.enabled first."
            )

        docker_cmd = self.build_docker_command(command, worktree_path)
        if not self.is_available():
            raise CommandExecutionError("Docker binary or daemon is unavailable.")

        timeout = timeout_seconds if timeout_seconds is not None else self._config.timeout_seconds
        try:
            proc = subprocess.Popen(
                docker_cmd,
                cwd=str(worktree_path),
                env=self._build_safe_env(),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                shell=False,
            )
        except OSError as exc:
            raise CommandExecutionError(
                f"Failed to launch Docker container via '{self._docker_binary}': {exc}"
            ) from exc

        try:
            stdout, stderr = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            self._terminate_process_tree(proc)
            try:
                out, err = proc.communicate(timeout=2)
            except Exception:
                out, err = "", ""
            return CommandResult(
                command=docker_cmd,
                returncode=-1,
                stdout=self._truncate_output(out or ""),
                stderr=self._truncate_output(err or ""),
                timed_out=True,
            )

        returncode = proc.returncode if proc.returncode is not None else 0
        if returncode == 125:
            raise CommandExecutionError(
                f"Docker daemon/container invocation failed: {stderr.strip() or 'exit 125'}"
            )

        return CommandResult(
            command=docker_cmd,
            returncode=returncode,
            stdout=self._truncate_output(stdout),
            stderr=self._truncate_output(stderr),
            timed_out=False,
        )
