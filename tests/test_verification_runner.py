from pathlib import Path

from frontman.agents.contracts import VerificationDecision
from frontman.verification import VerificationRunner
from frontman.workspace.runner import CommandResult


class _FakeCommandRunner:
    def __init__(self, codes: dict[str, int]) -> None:
        self._codes = codes

    def run(self, command: list[str], *, cwd: Path, **_: object) -> CommandResult:
        code = self._codes.get(command[0], 0)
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


def test_verification_runner_pass_and_fail(tmp_path: Path) -> None:
    (tmp_path / "tests").mkdir()
    (tmp_path / "src").mkdir()
    (tmp_path / "pyproject.toml").write_text("[tool.ruff]\n[tool.mypy]\n", encoding="utf-8")

    ok_runner = VerificationRunner(command_runner=_FakeCommandRunner({}))  # type: ignore[arg-type]
    ok_report = ok_runner.run(tmp_path)
    assert ok_report.decision == VerificationDecision.PASS
    assert ok_report.missing_capabilities == []

    fail_runner = VerificationRunner(
        command_runner=_FakeCommandRunner({"pytest": 1})  # type: ignore[arg-type]
    )
    fail_report = fail_runner.run(tmp_path)
    assert fail_report.decision == VerificationDecision.FAIL
