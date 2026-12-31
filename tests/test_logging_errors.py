import asyncio
import io
import json
import logging
import uuid

import pytest
from pydantic import SecretStr

from frontman.core.errors import (
    ApprovalWorkflowError,
    ArtifactError,
    BudgetError,
    ConfigurationError,
    DatabaseError,
    FrontmanError,
    RecoveryError,
    SecurityPolicyError,
    ValidationError,
    WorkflowError,
)
from frontman.core.logging import (
    REDACTED_MARKER,
    SECRET_STR_REDACTED,
    SecretRedactingFilter,
    StructuredJsonFormatter,
    TextFormatter,
    bind_log_context,
    configure_logging,
    get_log_context,
    get_logger,
    redact_secrets,
)


def test_error_hierarchy_defaults_and_metadata() -> None:
    err_classes = [
        ConfigurationError,
        DatabaseError,
        ArtifactError,
        WorkflowError,
        ApprovalWorkflowError,
        BudgetError,
        SecurityPolicyError,
        RecoveryError,
        ValidationError,
    ]
    for cls in err_classes:
        err = cls("failure detail")
        assert isinstance(err, FrontmanError)
        assert isinstance(err, Exception)
        assert err.code == cls.default_code
        assert err.recoverable == cls.default_recoverable
        assert err.context == {}
        assert str(err) == "failure detail"

    custom = BudgetError(
        "token limit reached",
        code="PROJECT_BUDGET_EXCEEDED",
        recoverable=True,
        context={"project_id": "abc", "limit": 1000},
    )
    assert custom.code == "PROJECT_BUDGET_EXCEEDED"
    assert custom.recoverable is True
    assert custom.context == {"project_id": "abc", "limit": 1000}
    serialized = custom.to_dict()
    assert serialized == {
        "error_type": "BudgetError",
        "code": "PROJECT_BUDGET_EXCEEDED",
        "message": "token limit reached",
        "recoverable": True,
        "context": {"project_id": "abc", "limit": 1000},
    }


def test_redact_secrets_patterns() -> None:
    raw = (
        "groq=gsk_supersecret123456 "
        "aws=AKIAIOSFODNN7EXAMPLE "
        "gh=ghp_1234567890abcdef "
        "pat=github_pat_abc123_xyz "
        "auth='Bearer eyJhbGciOiJIUzI1NiJ9.payload.sig' "
        "db=postgresql+psycopg://admin:dbpass123@localhost:5432/frontman "
        "wrapped=SecretStr('my_hidden_token')"
    )
    cleaned = redact_secrets(raw)

    assert "gsk_supersecret123456" not in cleaned
    assert "AKIAIOSFODNN7EXAMPLE" not in cleaned
    assert "ghp_1234567890abcdef" not in cleaned
    assert "github_pat_abc123_xyz" not in cleaned
    assert "eyJhbGciOiJIUzI1NiJ9" not in cleaned
    assert "dbpass123" not in cleaned
    assert "my_hidden_token" not in cleaned
    assert "postgresql+psycopg://admin:[REDACTED]@localhost:5432/frontman" in cleaned
    assert SECRET_STR_REDACTED in cleaned
    assert f"Bearer {REDACTED_MARKER}" in cleaned


def test_secret_redacting_filter_handles_args_and_secret_str() -> None:
    flt = SecretRedactingFilter()
    record = logging.LogRecord(
        name="frontman.test",
        level=logging.INFO,
        pathname=__file__,
        lineno=10,
        msg="key=%s secret=%s db=%s",
        args=(
            "gsk_secretvalue999",
            SecretStr("raw-secret-value"),
            "postgresql://user:superpass@dbhost:5432/app",
        ),
        exc_info=None,
    )
    record.extra_token = "ghp_extratoken123"

    assert flt.filter(record) is True
    rendered = record.getMessage()
    assert "gsk_secretvalue999" not in rendered
    assert "raw-secret-value" not in rendered
    assert "superpass" not in rendered
    assert "ghp_extratoken123" not in str(record.extra_token)


def test_structured_json_logging_and_context_binding() -> None:
    buf = io.StringIO()
    configure_logging(level="DEBUG", fmt="json", stream=buf)
    logger = get_logger("frontman.test.json")

    proj_id = uuid.uuid4()
    run_id = uuid.uuid4()
    task_id = uuid.uuid4()

    with bind_log_context(project_id=proj_id, run_id=run_id):
        assert get_log_context()["project_id"] == str(proj_id)
        with bind_log_context(task_id=task_id, agent_role="implementer"):
            logger.info("Executing task with token gsk_should_be_redacted")
        assert "task_id" not in get_log_context()
        assert get_log_context()["run_id"] == str(run_id)

    assert get_log_context() == {}

    lines = [line for line in buf.getvalue().splitlines() if line.strip()]
    assert len(lines) == 1
    payload = json.loads(lines[0])
    assert payload["level"] == "INFO"
    assert payload["logger"] == "frontman.test.json"
    assert payload["project_id"] == str(proj_id)
    assert payload["run_id"] == str(run_id)
    assert payload["task_id"] == str(task_id)
    assert payload["agent_role"] == "implementer"
    assert "gsk_should_be_redacted" not in payload["message"]
    assert REDACTED_MARKER in payload["message"]


def test_text_formatter_and_invalid_config() -> None:
    buf = io.StringIO()
    configure_logging(level="INFO", fmt="text", stream=buf)
    logger = get_logger("frontman.test.text")

    with bind_log_context(project_id="proj-1", agent_role="verifier"):
        logger.warning("Failed connecting to postgres://u:pass123@host:5432/db")

    output = buf.getvalue()
    assert "WARNING" in output
    assert "project_id=proj-1" in output
    assert "agent_role=verifier" in output
    assert "pass123" not in output
    assert isinstance(
        logging.getLogger().handlers[-1].formatter,
        (TextFormatter, StructuredJsonFormatter),
    )

    with pytest.raises(ConfigurationError):
        configure_logging(level="INVALID", fmt="json")

    with pytest.raises(ConfigurationError):
        configure_logging(level="INFO", fmt="yaml")


def test_bind_log_context_async_isolation() -> None:
    async def worker(tag: str) -> str:
        with bind_log_context(task_id=tag):
            await asyncio.sleep(0.01)
            return str(get_log_context()["task_id"])

    async def run_both() -> tuple[str, str]:
        return await asyncio.gather(worker("task-a"), worker("task-b"))

    res_a, res_b = asyncio.run(run_both())
    assert res_a == "task-a"
    assert res_b == "task-b"
    assert get_log_context() == {}
