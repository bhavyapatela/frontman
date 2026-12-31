import json
from pathlib import Path
from uuid import uuid4

from frontman.agents.contracts import ArtifactType, VerificationDecision
from frontman.orchestrator.artifacts import ArtifactService
from frontman.verification import VerificationRunner, persist_evidence
from frontman.workspace.docker_isolation import DockerIsolationConfig, DockerIsolationRunner
from frontman.workspace.runner import CommandExecutionError, CommandResult


class _FakeCommandRunner:
    def __init__(self, codes: dict[str, int]) -> None:
        self._codes = codes
        self.commands: list[list[str]] = []

    def run(self, command: list[str], *, cwd: Path, **_: object) -> CommandResult:
        _ = cwd
        self.commands.append(list(command))
        key = " ".join(command[:2]) if len(command) >= 2 else command[0]
        code = self._codes.get(key, self._codes.get(command[0], 0))
        return CommandResult(
            command=command,
            returncode=code,
            stdout="ok" if code == 0 else "",
            stderr="" if code == 0 else "error",
            timed_out=False,
        )


def test_verification_runner_missing_capabilities_returns_inconclusive(tmp_path: Path) -> None:
    runner = VerificationRunner(command_runner=_FakeCommandRunner({}))  # type: ignore[arg-type]
    report = runner.run(tmp_path)
    assert report.decision == VerificationDecision.INCONCLUSIVE
    assert set(report.missing_capabilities) == {
        "missing_test_suite",
        "missing_linter",
        "missing_typechecker",
    }
    assert report.evidence_checksum.startswith("sha256:")
    assert report.evidence_payload["decision"] == "INCONCLUSIVE"


def test_verification_runner_pass_and_fail(tmp_path: Path) -> None:
    (tmp_path / "tests").mkdir()
    (tmp_path / "src").mkdir()
    (tmp_path / "pyproject.toml").write_text("[tool.ruff]\n[tool.mypy]\n", encoding="utf-8")

    fake_ok = _FakeCommandRunner({})
    ok_runner = VerificationRunner(command_runner=fake_ok)  # type: ignore[arg-type]
    ok_report = ok_runner.run(tmp_path)
    assert ok_report.decision == VerificationDecision.PASS
    assert ok_report.missing_capabilities == []
    assert [c.name for c in ok_report.checks] == ["pytest", "ruff", "ruff_format", "mypy"]
    assert ["ruff", "format", "--check", "."] in fake_ok.commands
    assert ok_report.evidence_payload["executed_count"] == 4
    assert ok_report.evidence_payload["failed_count"] == 0

    fail_runner = VerificationRunner(
        command_runner=_FakeCommandRunner({"pytest": 1})  # type: ignore[arg-type]
    )
    fail_report = fail_runner.run(tmp_path)
    assert fail_report.decision == VerificationDecision.FAIL
    assert fail_report.evidence_payload["failed_count"] == 1


def test_verification_runner_ruff_format_failure_with_ruff_toml(tmp_path: Path) -> None:
    (tmp_path / "ruff.toml").write_text("line-length = 100\n", encoding="utf-8")

    runner = VerificationRunner(
        command_runner=_FakeCommandRunner({"ruff check": 0, "ruff format": 1})  # type: ignore[arg-type]
    )
    report = runner.run(tmp_path)
    assert report.decision == VerificationDecision.FAIL
    format_check = next(c for c in report.checks if c.name == "ruff_format")
    assert format_check.status == "failed"
    assert format_check.command == ["ruff", "format", "--check", "."]


def test_verification_runner_docker_isolation_hook_and_persist_evidence(tmp_path: Path) -> None:
    (tmp_path / "tests").mkdir()

    class _FakeDockerRunner(DockerIsolationRunner):
        def run(
            self,
            command: list[str],
            *,
            worktree_path: Path,
            timeout_seconds: float | None = None,
            approved: bool = False,
        ) -> CommandResult:
            _ = (worktree_path, timeout_seconds, approved)
            if command[0] == "pytest":
                raise CommandExecutionError("Docker daemon unavailable")
            return CommandResult(command=command, returncode=0, stdout="ok", stderr="")

    docker_runner = _FakeDockerRunner(config=DockerIsolationConfig(enabled=True))
    runner = VerificationRunner(docker_runner=docker_runner, use_docker_isolation=True)
    report = runner.run(tmp_path)
    assert report.decision == VerificationDecision.FAIL
    assert "Docker daemon unavailable" in report.checks[0].output

    artifact_service = ArtifactService()
    project_id = uuid4()
    artifact = persist_evidence(None, project_id, artifact_service, report)
    assert artifact.type == ArtifactType.VERIFICATION_EVIDENCE.value
    assert artifact_service.verify_integrity(artifact) is True
    parsed = json.loads(artifact.content)
    assert parsed["evidence_checksum"] == report.evidence_checksum
