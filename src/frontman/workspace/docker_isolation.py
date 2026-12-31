from pathlib import Path

from pydantic import BaseModel

from frontman.workspace.runner import DEFAULT_MAX_OUTPUT_CHARS, CommandExecutionError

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
