import hashlib
import json
import uuid
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from frontman.agents.contracts import ArtifactType, VerificationDecision
from frontman.db.models import Artifact
from frontman.orchestrator.artifacts import ArtifactRecord, ArtifactService
from frontman.workspace.docker_isolation import DockerIsolationConfig, DockerIsolationRunner
from frontman.workspace.runner import (
    ApprovalRequiredError,
    CommandExecutionError,
    CommandRunner,
)


class CheckResult(BaseModel):
    name: str
    status: str
    returncode: int | None = None
    output: str = ""
    command: list[str] = Field(default_factory=list)


class VerificationReport(BaseModel):
    decision: VerificationDecision
    checks: list[CheckResult] = Field(default_factory=list)
    missing_capabilities: list[str] = Field(default_factory=list)
    evidence_summary: str
    evidence_checksum: str
    evidence_payload: dict[str, Any] = Field(default_factory=dict)


class VerificationRunner:
    def __init__(
        self,
        command_runner: CommandRunner | None = None,
        *,
        docker_runner: DockerIsolationRunner | None = None,
        use_docker_isolation: bool = False,
    ) -> None:
        self._runner = command_runner or CommandRunner()
        self._docker_runner = docker_runner
        self._use_docker_isolation = use_docker_isolation

    def run(self, worktree_path: Path) -> VerificationReport:
        checks: list[CheckResult] = []
        missing: list[str] = []
        pyproject = worktree_path / "pyproject.toml"
        pyproject_text = pyproject.read_text(encoding="utf-8") if pyproject.is_file() else ""

        if (worktree_path / "tests").is_dir():
            checks.append(self._run_check("pytest", ["pytest", "-q"], worktree_path))
        else:
            missing.append("missing_test_suite")
            checks.append(CheckResult(name="pytest", status="missing"))

        if (worktree_path / "ruff.toml").is_file() or "[tool.ruff]" in pyproject_text:
            checks.append(self._run_check("ruff", ["ruff", "check", "."], worktree_path))
            checks.append(
                self._run_check(
                    "ruff_format",
                    ["ruff", "format", "--check", "."],
                    worktree_path,
                )
            )
        else:
            missing.append("missing_linter")
            checks.append(CheckResult(name="ruff", status="missing"))

        if "[tool.mypy]" in pyproject_text and (worktree_path / "src").is_dir():
            checks.append(self._run_check("mypy", ["mypy", "src/"], worktree_path))
        else:
            missing.append("missing_typechecker")
            checks.append(CheckResult(name="mypy", status="missing"))

        executed = [c for c in checks if c.status in {"passed", "failed"}]
        failed = [c for c in executed if c.status == "failed"]

        if failed:
            decision = VerificationDecision.FAIL
        elif not executed:
            decision = VerificationDecision.INCONCLUSIVE
        else:
            decision = VerificationDecision.PASS

        summary = "; ".join(f"{c.name}={c.status}" for c in checks)
        evidence_payload: dict[str, Any] = {
            "decision": decision.value,
            "checks": [c.model_dump(mode="json") for c in checks],
            "missing_capabilities": list(missing),
            "executed_count": len(executed),
            "failed_count": len(failed),
            "summary": summary,
        }
        canonical = json.dumps(evidence_payload, sort_keys=True, separators=(",", ":"))
        checksum = f"sha256:{hashlib.sha256(canonical.encode('utf-8')).hexdigest()}"
        return VerificationReport(
            decision=decision,
            checks=checks,
            missing_capabilities=missing,
            evidence_summary=summary,
            evidence_checksum=checksum,
            evidence_payload=evidence_payload,
        )

    def _run_check(self, name: str, command: list[str], cwd: Path) -> CheckResult:
        if self._use_docker_isolation:
            docker_runner = self._docker_runner or DockerIsolationRunner(
                config=DockerIsolationConfig(enabled=True)
            )
            try:
                res = docker_runner.run(command, worktree_path=cwd)
            except ApprovalRequiredError:
                raise
            except CommandExecutionError as exc:
                return CheckResult(
                    name=name,
                    status="failed",
                    returncode=None,
                    output=str(exc)[:2000],
                    command=list(command),
                )
        else:
            res = self._runner.run(command, cwd=cwd)

        status = "passed" if (not res.timed_out and res.returncode == 0) else "failed"
        combined = (res.stdout + "\n" + res.stderr).strip()
        return CheckResult(
            name=name,
            status=status,
            returncode=res.returncode,
            output=combined[:2000],
            command=list(command),
        )


def persist_evidence(
    session: Session | None,
    project_id: uuid.UUID,
    artifact_service: ArtifactService,
    report: VerificationReport,
) -> Artifact | ArtifactRecord:
    """Persist a ``VerificationReport`` as a checksummed ``VERIFICATION_EVIDENCE`` artifact."""
    serialized = json.dumps(report.model_dump(mode="json"), indent=2, sort_keys=True)
    return artifact_service.create_artifact(
        session,
        project_id=project_id,
        artifact_type=ArtifactType.VERIFICATION_EVIDENCE,
        content=serialized,
    )
