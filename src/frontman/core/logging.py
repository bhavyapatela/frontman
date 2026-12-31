import json
import logging
import re
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any, TextIO

from pydantic import SecretStr

from frontman.core.errors import ConfigurationError

REDACTED_MARKER = "[REDACTED]"
SECRET_STR_REDACTED = "SecretStr('**********')"

_GROQ_KEY_RE = re.compile(r"\bgsk_[A-Za-z0-9_-]+")
_AWS_KEY_RE = re.compile(r"\bAKIA[0-9A-Za-z]+")
_GITHUB_TOKEN_RE = re.compile(r"\b(?:ghp|github_pat)_[A-Za-z0-9_]+")
_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+")
_URL_PASSWORD_RE = re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://[^:/@\s]+:)([^@\s]+)(@)")
_SECRET_STR_RE = re.compile(r"SecretStr\((['\"]).*?\1\)")

_UNSET: Any = object()
_LOG_CONTEXT: ContextVar[dict[str, Any] | None] = ContextVar("frontman_log_context", default=None)

_VALID_LOG_LEVELS: dict[str, int] = {
    "DEBUG": logging.DEBUG,
    "INFO": logging.INFO,
    "WARNING": logging.WARNING,
    "WARN": logging.WARNING,
    "ERROR": logging.ERROR,
    "CRITICAL": logging.CRITICAL,
}

_STANDARD_RECORD_ATTRS: frozenset[str] = frozenset(
    {
        "args",
        "asctime",
        "created",
        "exc_info",
        "exc_text",
        "filename",
        "funcName",
        "levelname",
        "levelno",
        "lineno",
        "module",
        "msecs",
        "message",
        "msg",
        "name",
        "pathname",
        "process",
        "processName",
        "relativeCreated",
        "stack_info",
        "thread",
        "threadName",
        "taskName",
    }
)


def redact_secrets(text: str) -> str:
    """Redact API keys, tokens, URL credentials, and SecretStr markers from text."""
    redacted = _URL_PASSWORD_RE.sub(rf"\1{REDACTED_MARKER}\3", text)
    redacted = _GROQ_KEY_RE.sub(REDACTED_MARKER, redacted)
    redacted = _AWS_KEY_RE.sub(REDACTED_MARKER, redacted)
    redacted = _GITHUB_TOKEN_RE.sub(REDACTED_MARKER, redacted)
    redacted = _BEARER_RE.sub(f"Bearer {REDACTED_MARKER}", redacted)
    redacted = _SECRET_STR_RE.sub(SECRET_STR_REDACTED, redacted)
    return redacted


def redact_value(value: Any) -> Any:
    """Recursively redact secrets inside strings, SecretStr values, and containers."""
    if isinstance(value, SecretStr):
        return SECRET_STR_REDACTED
    if isinstance(value, str):
        return redact_secrets(value)
    if isinstance(value, dict):
        return {k: redact_value(v) for k, v in value.items()}
    if isinstance(value, tuple):
        return tuple(redact_value(item) for item in value)
    if isinstance(value, list):
        return [redact_value(item) for item in value]
    return value


class SecretRedactingFilter(logging.Filter):
    """Logging filter that strips secrets from messages, arguments, and extras."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, SecretStr):
            record.msg = SECRET_STR_REDACTED
        elif isinstance(record.msg, str):
            record.msg = redact_secrets(record.msg)

        if record.args is not None:
            record.args = redact_value(record.args)

        if isinstance(record.exc_text, str):
            record.exc_text = redact_secrets(record.exc_text)

        for key, val in list(record.__dict__.items()):
            if key not in _STANDARD_RECORD_ATTRS:
                record.__dict__[key] = redact_value(val)

        return True


def get_log_context() -> dict[str, Any]:
    """Return a shallow copy of the active structured logging context."""
    current = _LOG_CONTEXT.get()
    return dict(current) if current is not None else {}


@contextmanager
def bind_log_context(
    *,
    project_id: uuid.UUID | str | None = _UNSET,
    run_id: uuid.UUID | str | None = _UNSET,
    task_id: uuid.UUID | str | None = _UNSET,
    agent_role: str | None = _UNSET,
    **extra: Any,
) -> Iterator[dict[str, Any]]:
    """Bind structured correlation fields for the active async/sync context."""
    updated = get_log_context()
    bound_fields: dict[str, Any] = {
        "project_id": project_id,
        "run_id": run_id,
        "task_id": task_id,
        "agent_role": agent_role,
    }
    bound_fields.update(extra)

    for key, value in bound_fields.items():
        if value is _UNSET:
            continue
        if value is None:
            updated.pop(key, None)
        elif isinstance(value, uuid.UUID):
            updated[key] = str(value)
        else:
            updated[key] = redact_value(value)

    token = _LOG_CONTEXT.set(updated)
    try:
        yield dict(updated)
    finally:
        _LOG_CONTEXT.reset(token)


class StructuredJsonFormatter(logging.Formatter):
    """Formats log records as single-line JSON objects with bound context."""

    def format(self, record: logging.LogRecord) -> str:
        timestamp = datetime.fromtimestamp(record.created, tz=UTC).isoformat()
        payload: dict[str, Any] = {
            "timestamp": timestamp,
            "level": record.levelname,
            "logger": record.name,
            "message": redact_secrets(record.getMessage()),
        }

        for key, value in get_log_context().items():
            payload[key] = redact_value(value)

        for key, value in record.__dict__.items():
            if key not in _STANDARD_RECORD_ATTRS and key not in payload:
                payload[key] = redact_value(value)

        if record.exc_info:
            payload["exception"] = redact_secrets(self.formatException(record.exc_info))
        elif isinstance(record.exc_text, str) and record.exc_text:
            payload["exception"] = redact_secrets(record.exc_text)

        return json.dumps(payload, default=str)


class TextFormatter(logging.Formatter):
    """Formats log records as human-readable redacted lines with bound context."""

    def format(self, record: logging.LogRecord) -> str:
        timestamp = datetime.fromtimestamp(record.created, tz=UTC).isoformat()
        message = redact_secrets(record.getMessage())
        ctx = get_log_context()
        if ctx:
            ctx_str = " ".join(f"{k}={redact_value(v)}" for k, v in ctx.items())
            line = f"{timestamp} | {record.levelname} | {record.name} | [{ctx_str}] {message}"
        else:
            line = f"{timestamp} | {record.levelname} | {record.name} | {message}"

        if record.exc_info:
            exc_text = redact_secrets(self.formatException(record.exc_info))
            line = f"{line}\n{exc_text}"
        elif isinstance(record.exc_text, str) and record.exc_text:
            line = f"{line}\n{redact_secrets(record.exc_text)}"
        return line


class _FrontmanStreamHandler(logging.StreamHandler[TextIO]):
    """Internal stream handler marker for idempotent logging configuration."""


def configure_logging(
    level: str = "INFO",
    fmt: str = "json",
    *,
    stream: TextIO | None = None,
) -> logging.Logger:
    """Configure FRONTMAN structured logging with secret redaction."""
    normalized_level = level.strip().upper()
    if normalized_level not in _VALID_LOG_LEVELS:
        raise ConfigurationError(
            f"Invalid log level: {level!r}.",
            code="INVALID_LOG_LEVEL",
            context={"level": level},
        )

    normalized_fmt = fmt.strip().lower()
    if normalized_fmt not in {"json", "text"}:
        raise ConfigurationError(
            f"Invalid log format: {fmt!r}. Expected 'json' or 'text'.",
            code="INVALID_LOG_FORMAT",
            context={"fmt": fmt},
        )

    numeric_level = _VALID_LOG_LEVELS[normalized_level]
    formatter: logging.Formatter = (
        StructuredJsonFormatter() if normalized_fmt == "json" else TextFormatter()
    )

    root_logger = logging.getLogger()
    for existing in list(root_logger.handlers):
        if isinstance(existing, _FrontmanStreamHandler):
            root_logger.removeHandler(existing)

    handler = _FrontmanStreamHandler(stream)
    handler.setLevel(numeric_level)
    handler.setFormatter(formatter)
    handler.addFilter(SecretRedactingFilter())

    root_logger.addHandler(handler)
    root_logger.setLevel(numeric_level)

    frontman_logger = logging.getLogger("frontman")
    frontman_logger.setLevel(numeric_level)
    frontman_logger.propagate = True
    return frontman_logger


def get_logger(name: str) -> logging.Logger:
    """Return a configured logger instance for the given module or component name."""
    return logging.getLogger(name)
