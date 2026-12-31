import asyncio
import random
from collections.abc import Awaitable, Callable
from typing import Any

import groq
from pydantic import BaseModel, SecretStr, ValidationError

from frontman.llm.circuit_breaker import CircuitBreaker
from frontman.llm.contracts import LLMRequest, LLMResponse
from frontman.llm.errors import (
    LLMAuthError,
    LLMConnectionError,
    LLMInvalidRequestError,
    LLMInvalidResponseError,
    LLMProviderError,
    LLMRateLimitError,
    LLMServerError,
    LLMTimeoutError,
)


def _extract_retry_after(exc: groq.APIStatusError) -> float | None:
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", None)
    if not headers:
        return None
    raw = headers.get("retry-after") or headers.get("Retry-After")
    if raw is None:
        return None
    try:
        return max(0.0, float(raw))
    except ValueError:
        return None


class GroqAdapter:
    provider_name = "groq"

    def __init__(
        self,
        api_key: SecretStr,
        default_model: str = "llama-3.3-70b-versatile",
        max_retries: int = 3,
        timeout_seconds: float = 30.0,
        base_backoff_seconds: float = 0.5,
        client: Any | None = None,
        sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
        circuit_breaker: CircuitBreaker | None = None,
    ) -> None:
        self._default_model = default_model
        self._max_retries = max_retries
        self._base_backoff_seconds = base_backoff_seconds
        self._sleep = sleep_fn
        self._circuit_breaker = circuit_breaker
        self._client = client or groq.AsyncGroq(
            api_key=api_key.get_secret_value(),
            timeout=timeout_seconds,
            max_retries=0,
        )

    async def complete(self, request: LLMRequest) -> LLMResponse:
        model = request.model or self._default_model
        payload: dict[str, Any] = {
            "model": model,
            "messages": [{"role": m.role.value, "content": m.content} for m in request.messages],
            "temperature": request.temperature,
            "max_tokens": request.max_tokens,
        }
        if request.response_schema is not None:
            payload["response_format"] = {"type": "json_object"}

        if self._circuit_breaker is not None:
            return await self._circuit_breaker.call(
                self._complete_with_retries,
                payload,
                model=model,
                request=request,
            )
        return await self._complete_with_retries(payload, model=model, request=request)

    async def _complete_with_retries(
        self,
        payload: dict[str, Any],
        *,
        model: str,
        request: LLMRequest,
    ) -> LLMResponse:
        attempt = 0
        while True:
            try:
                raw_response = await self._client.chat.completions.create(**payload)
                return self._normalize_response(raw_response, model=model, request=request)
            except LLMProviderError as err:
                translated = err
            except Exception as exc:
                translated = self._translate_error(exc)

            if not translated.retryable or attempt >= self._max_retries:
                raise translated

            delay = self._compute_delay(attempt, translated)
            attempt += 1
            await self._sleep(delay)

    def _compute_delay(self, attempt: int, error: LLMProviderError) -> float:
        if isinstance(error, LLMRateLimitError) and error.retry_after is not None:
            return error.retry_after
        base = self._base_backoff_seconds * (2**attempt)
        jitter = random.uniform(0.0, self._base_backoff_seconds * 0.5)
        return float(base + jitter)

    def _translate_error(self, exc: Exception) -> LLMProviderError:
        if isinstance(exc, groq.AuthenticationError):
            return LLMAuthError("Groq authentication failed.", provider=self.provider_name)
        if isinstance(exc, groq.RateLimitError):
            return LLMRateLimitError(
                "Groq rate limit exceeded.",
                provider=self.provider_name,
                retry_after=_extract_retry_after(exc),
            )
        if isinstance(exc, groq.APITimeoutError):
            return LLMTimeoutError("Groq request timed out.", provider=self.provider_name)
        if isinstance(exc, groq.APIConnectionError):
            return LLMConnectionError("Failed to connect to Groq API.", provider=self.provider_name)
        if isinstance(exc, groq.BadRequestError):
            return LLMInvalidRequestError(
                "Invalid request sent to Groq API.", provider=self.provider_name
            )
        if isinstance(exc, groq.APIStatusError):
            if exc.status_code in {401, 403}:
                return LLMAuthError("Groq authentication failed.", provider=self.provider_name)
            if exc.status_code == 408:
                return LLMTimeoutError("Groq request timed out.", provider=self.provider_name)
            if exc.status_code == 429:
                return LLMRateLimitError(
                    "Groq rate limit exceeded.",
                    provider=self.provider_name,
                    retry_after=_extract_retry_after(exc),
                )
            if exc.status_code in {400, 422}:
                return LLMInvalidRequestError(
                    f"Invalid request sent to Groq API (HTTP {exc.status_code}).",
                    provider=self.provider_name,
                )
            if exc.status_code >= 500:
                return LLMServerError(
                    f"Groq server error (HTTP {exc.status_code}).", provider=self.provider_name
                )
        return LLMProviderError(
            "Unexpected Groq provider error.", provider=self.provider_name, retryable=False
        )

    def _normalize_response(
        self, raw_response: Any, *, model: str, request: LLMRequest
    ) -> LLMResponse:
        choices = getattr(raw_response, "choices", None)
        if not choices:
            raise LLMInvalidResponseError(
                "Groq response contained no choices.", provider=self.provider_name
            )

        choice = choices[0]
        message = getattr(choice, "message", None)
        content = getattr(message, "content", None)
        if content is None:
            raise LLMInvalidResponseError(
                "Groq response contained empty content.", provider=self.provider_name
            )

        parsed: BaseModel | None = None
        if request.response_schema is not None:
            try:
                parsed = request.response_schema.model_validate_json(content)
            except ValidationError as exc:
                raise LLMInvalidResponseError(
                    "Groq response failed structured schema validation.",
                    provider=self.provider_name,
                ) from exc

        usage = getattr(raw_response, "usage", None)
        if usage is not None:
            prompt_tokens = getattr(usage, "prompt_tokens", None)
            completion_tokens = getattr(usage, "completion_tokens", None)
            total_tokens = getattr(usage, "total_tokens", None)
            usage_estimated = prompt_tokens is None or completion_tokens is None
        else:
            prompt_tokens = None
            completion_tokens = None
            total_tokens = None
            usage_estimated = True

        return LLMResponse(
            content=content,
            parsed=parsed,
            provider=self.provider_name,
            model=getattr(raw_response, "model", None) or model,
            finish_reason=getattr(choice, "finish_reason", None),
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
            usage_estimated=usage_estimated,
            metadata=request.metadata,
        )
