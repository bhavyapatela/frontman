import time
from collections.abc import Awaitable, Callable
from enum import StrEnum
from typing import ParamSpec, TypeVar

from pydantic import BaseModel

from frontman.llm.errors import LLMProviderError

_P = ParamSpec("_P")
_R = TypeVar("_R")


class CircuitState(StrEnum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


class CircuitBreakerSnapshot(BaseModel):
    provider_name: str
    state: CircuitState
    failure_count: int
    failure_threshold: int
    recovery_timeout_seconds: float
    half_open_in_flight: bool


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


class CircuitBreaker:
    def __init__(
        self,
        failure_threshold: int = 5,
        recovery_timeout_seconds: float = 30.0,
        *,
        clock: Callable[[], float] = time.monotonic,
        provider_name: str = "circuit_breaker",
    ) -> None:
        if failure_threshold < 1:
            raise ValueError("failure_threshold must be >= 1.")
        if recovery_timeout_seconds < 0.0:
            raise ValueError("recovery_timeout_seconds must be >= 0.")

        self._failure_threshold = failure_threshold
        self._recovery_timeout_seconds = recovery_timeout_seconds
        self._clock = clock
        self._provider_name = provider_name
        self._state = CircuitState.CLOSED
        self._failure_count = 0
        self._opened_at: float | None = None
        self._half_open_in_flight = False

    @property
    def failure_threshold(self) -> int:
        return self._failure_threshold

    @property
    def recovery_timeout_seconds(self) -> float:
        return self._recovery_timeout_seconds

    @property
    def failure_count(self) -> int:
        return self._failure_count

    @property
    def state(self) -> CircuitState:
        if self._state == CircuitState.OPEN and self._opened_at is not None:
            if self._clock() - self._opened_at >= self._recovery_timeout_seconds:
                return CircuitState.HALF_OPEN
        return self._state

    @property
    def half_open_in_flight(self) -> bool:
        return self._half_open_in_flight

    def snapshot(self) -> CircuitBreakerSnapshot:
        return CircuitBreakerSnapshot(
            provider_name=self._provider_name,
            state=self.state,
            failure_count=self._failure_count,
            failure_threshold=self._failure_threshold,
            recovery_timeout_seconds=self._recovery_timeout_seconds,
            half_open_in_flight=self._half_open_in_flight,
        )

    def reset(self) -> None:
        self._state = CircuitState.CLOSED
        self._failure_count = 0
        self._opened_at = None
        self._half_open_in_flight = False

    def record_success(self) -> None:
        self.reset()

    def record_failure(self) -> None:
        self._half_open_in_flight = False
        current = self.state
        if current == CircuitState.HALF_OPEN:
            self._state = CircuitState.OPEN
            self._opened_at = self._clock()
            self._failure_count = self._failure_threshold
            return

        self._failure_count += 1
        if self._failure_count >= self._failure_threshold:
            self._state = CircuitState.OPEN
            self._opened_at = self._clock()

    def _acquire_call(self) -> None:
        current = self.state
        if current == CircuitState.OPEN:
            remaining: float | None = None
            if self._opened_at is not None:
                elapsed = max(0.0, self._clock() - self._opened_at)
                remaining = max(0.0, self._recovery_timeout_seconds - elapsed)
            raise CircuitBreakerOpenError(
                f"Circuit breaker '{self._provider_name}' is open.",
                provider=self._provider_name,
                retry_after=remaining,
            )
        if current == CircuitState.HALF_OPEN:
            if self._half_open_in_flight:
                raise CircuitBreakerOpenError(
                    f"Circuit breaker '{self._provider_name}' half-open probe in progress.",
                    provider=self._provider_name,
                    retry_after=0.0,
                )
            self._state = CircuitState.HALF_OPEN
            self._half_open_in_flight = True

    async def call(
        self,
        fn: Callable[_P, Awaitable[_R]],
        *args: _P.args,
        **kwargs: _P.kwargs,
    ) -> _R:
        self._acquire_call()
        try:
            result = await fn(*args, **kwargs)
        except Exception:
            self.record_failure()
            raise
        except BaseException:
            self._half_open_in_flight = False
            raise
        self.record_success()
        return result
