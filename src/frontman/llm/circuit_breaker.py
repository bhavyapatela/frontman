from enum import StrEnum

from frontman.llm.errors import LLMProviderError


class CircuitState(StrEnum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


class CircuitBreakerOpenError(LLMProviderError):
    def __init__(
        self,
        message: str = "Circuit breaker is open.",
        *,
        provider: str = "circuit_breaker",
        retry_after: float | None = None,
    ) -> None:
        super().__init__(message, provider=provider, retryable=True)
        self.retry_after = retry_after
