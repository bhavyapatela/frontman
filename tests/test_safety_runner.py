from pathlib import Path

import pytest

from frontman.workspace import (
    ApprovalRequiredError,
    CommandDeniedError,
    CommandRunner,
    PolicyDecision,
    SafetyPolicy,
)


def test_safety_policy_decisions() -> None:
    policy = SafetyPolicy()
    assert policy.evaluate_command(["pytest", "-v"]).decision == PolicyDecision.ALLOW
    assert policy.evaluate_command(["git", "status"]).decision == PolicyDecision.ALLOW
    assert policy.evaluate_command(["git", "push"]).decision == PolicyDecision.DENY
    assert policy.evaluate_command(["cat", ".env"]).decision == PolicyDecision.DENY
    assert policy.evaluate_command(["alembic", "upgrade", "head"]).decision == (
        PolicyDecision.REQUIRE_APPROVAL
    )
    assert policy.evaluate_command(["unknown_tool"]).decision == PolicyDecision.DENY


def test_command_runner_blocks_denied_and_unapproved(tmp_path: Path) -> None:
    runner = CommandRunner()
    with pytest.raises(CommandDeniedError):
        runner.run(["git", "push"], cwd=tmp_path)

    with pytest.raises(ApprovalRequiredError):
        runner.run(["pip", "install", "foo"], cwd=tmp_path)


def test_command_runner_strips_secrets_from_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("GROQ_API_KEY", "secret-val")
    runner = CommandRunner()
    safe_env = runner._build_safe_env()
    assert "GROQ_API_KEY" not in safe_env


def test_safety_blocks_metacharacters_and_shell_interpreters() -> None:
    policy = SafetyPolicy()
    for cmd in (
        ["pytest", "-q;rm"],
        ["pytest", "a&&b"],
        ["pytest", "a||b"],
        ["pytest", "a|b"],
        ["pytest", "`whoami`"],
        ["pytest", "$(id)"],
        ["pytest", "out>file"],
        ["pytest", "in<file"],
    ):
        ev = policy.evaluate_command(cmd)
        assert ev.decision == PolicyDecision.DENY
        assert ev.category == "shell_injection"

    for shell in ("sh", "bash", "cmd", "powershell", "pwsh", "cmd.exe", "/bin/bash"):
        ev = policy.evaluate_command([shell, "-c", "echo hi"])
        assert ev.decision == PolicyDecision.DENY


def test_safety_blocks_secret_patterns() -> None:
    policy = SafetyPolicy()
    for arg in (
        ".env",
        ".env.production",
        "config/.env.local",
        "certs/server.pem",
        "keys/private.key",
        "~/.ssh/id_rsa",
        "keys/id_ed25519",
        "secrets.yaml",
        "--env-file=.env.staging",
    ):
        ev = policy.evaluate_command(["pytest", arg])
        assert ev.decision == PolicyDecision.DENY
        assert ev.category == "secret_protection"
