import logging
import re
from typing import Any

from pydantic import SecretStr

REDACTED_MARKER = "[REDACTED]"
SECRET_STR_REDACTED = "SecretStr('**********')"

_GROQ_KEY_RE = re.compile(r"\bgsk_[A-Za-z0-9_-]+")
_AWS_KEY_RE = re.compile(r"\bAKIA[0-9A-Za-z]+")
_GITHUB_TOKEN_RE = re.compile(r"\b(?:ghp|github_pat)_[A-Za-z0-9_]+")
_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+")
_URL_PASSWORD_RE = re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://[^:/@\s]+:)([^@\s]+)(@)")
_SECRET_STR_RE = re.compile(r"SecretStr\((['\"]).*?\1\)")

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
