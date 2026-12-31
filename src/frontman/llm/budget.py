import uuid
from typing import Protocol

from frontman.llm.contracts import LLMRequest, LLMResponse
from frontman.llm.errors import LLMProviderError
from frontman.llm.provider import LLMProvider


class TokenBudgetExceeded(LLMProviderError):
    def __init__(self, message: str, *, provider: str = "budget") -> None:
        super().__init__(message, provider=provider, retryable=False)


class TokenBudgetStore(Protocol):
    def reserve(
        self,
        *,
        project_id: uuid.UUID,
        task_id: uuid.UUID | None,
        estimated_tokens: int,
    ) -> uuid.UUID: ...

    def reconcile(
        self,
        *,
        reservation_id: uuid.UUID,
        actual_tokens: int,
        usage_estimated: bool,
    ) -> None: ...

    def release(self, *, reservation_id: uuid.UUID) -> None: ...


def estimate_fallback_tokens(text: str) -> int:
    return max(1, len(text) // 4)


class BudgetedLLMClient:
    def __init__(self, provider: LLMProvider, store: TokenBudgetStore) -> None:
        self._provider = provider
        self._store = store

    async def complete(
        self,
        request: LLMRequest,
        *,
        project_id: uuid.UUID,
        task_id: uuid.UUID | None = None,
    ) -> LLMResponse:
        prompt_chars = sum(len(m.content) for m in request.messages)
        estimated = estimate_fallback_tokens("x" * prompt_chars) + request.max_tokens
        reservation_id = self._store.reserve(
            project_id=project_id,
            task_id=task_id,
            estimated_tokens=estimated,
        )
        try:
            response = await self._provider.complete(request)
        except Exception:
            self._store.release(reservation_id=reservation_id)
            raise

        if response.prompt_tokens is not None and response.completion_tokens is not None:
            actual = response.prompt_tokens + response.completion_tokens
            usage_estimated = response.usage_estimated
        else:
            actual = estimate_fallback_tokens("x" * prompt_chars) + estimate_fallback_tokens(
                response.content
            )
            usage_estimated = True

        self._store.reconcile(
            reservation_id=reservation_id,
            actual_tokens=actual,
            usage_estimated=usage_estimated,
        )
        return response
