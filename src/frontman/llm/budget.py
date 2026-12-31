import inspect
import uuid
from collections.abc import Callable
from decimal import Decimal
from typing import Any, Protocol

from frontman.llm.circuit_breaker import CircuitBreaker
from frontman.llm.contracts import LLMRequest, LLMResponse
from frontman.llm.cost import CostEstimator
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


class TokenUsageRecorder(Protocol):
    def record(
        self,
        *,
        project_id: uuid.UUID,
        task_id: uuid.UUID | None,
        agent_role: str,
        provider: str,
        model: str,
        prompt_tokens: int,
        completion_tokens: int,
        cost_usd: Decimal | None,
        status: str,
    ) -> Any: ...


UsageRecorderLike = TokenUsageRecorder | Callable[..., Any]


def estimate_fallback_tokens(text: str) -> int:
    return max(1, len(text) // 4)


class BudgetedLLMClient:
    def __init__(
        self,
        provider: LLMProvider,
        store: TokenBudgetStore,
        *,
        cost_estimator: CostEstimator | None = None,
        usage_recorder: UsageRecorderLike | None = None,
        circuit_breaker: CircuitBreaker | None = None,
    ) -> None:
        self._provider = provider
        self._store = store
        self._cost_estimator = cost_estimator or CostEstimator()
        self._usage_recorder = usage_recorder
        self._circuit_breaker = circuit_breaker

    async def complete(
        self,
        request: LLMRequest,
        *,
        project_id: uuid.UUID,
        task_id: uuid.UUID | None = None,
    ) -> LLMResponse:
        resolved_task_id = task_id if task_id is not None else request.task_id
        agent_role = request.agent_role
        prompt_chars = sum(len(m.content) for m in request.messages)
        estimated = estimate_fallback_tokens("x" * prompt_chars) + request.max_tokens
        reservation_id = self._store.reserve(
            project_id=project_id,
            task_id=resolved_task_id,
            estimated_tokens=estimated,
        )
        try:
            if self._circuit_breaker is not None:
                response = await self._circuit_breaker.call(self._provider.complete, request)
            else:
                response = await self._provider.complete(request)
        except Exception:
            self._store.release(reservation_id=reservation_id)
            await self._record_usage_safely(
                project_id=project_id,
                task_id=resolved_task_id,
                agent_role=agent_role,
                provider=str(getattr(self._provider, "provider_name", "unknown")),
                model=request.model or str(getattr(self._provider, "_default_model", "unknown")),
                prompt_tokens=0,
                completion_tokens=0,
                cost_usd=Decimal("0.000000"),
                status="failed",
            )
            raise

        if response.prompt_tokens is not None and response.completion_tokens is not None:
            prompt_tokens = response.prompt_tokens
            completion_tokens = response.completion_tokens
            actual = prompt_tokens + completion_tokens
            usage_estimated = response.usage_estimated
        else:
            prompt_tokens = estimate_fallback_tokens("x" * prompt_chars)
            completion_tokens = estimate_fallback_tokens(response.content)
            actual = prompt_tokens + completion_tokens
            usage_estimated = True

        self._store.reconcile(
            reservation_id=reservation_id,
            actual_tokens=actual,
            usage_estimated=usage_estimated,
        )
        estimate = self._cost_estimator.estimate_cost(
            response.model,
            prompt_tokens,
            completion_tokens,
        )
        await self._emit_usage(
            project_id=project_id,
            task_id=resolved_task_id,
            agent_role=agent_role,
            provider=response.provider,
            model=response.model,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            cost_usd=estimate.cost_usd,
            status="succeeded",
        )
        return response

    async def _record_usage_safely(
        self,
        *,
        project_id: uuid.UUID,
        task_id: uuid.UUID | None,
        agent_role: str,
        provider: str,
        model: str,
        prompt_tokens: int,
        completion_tokens: int,
        cost_usd: Decimal | None,
        status: str,
    ) -> None:
        try:
            await self._emit_usage(
                project_id=project_id,
                task_id=task_id,
                agent_role=agent_role,
                provider=provider,
                model=model,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                cost_usd=cost_usd,
                status=status,
            )
        except Exception:
            return

    async def _emit_usage(
        self,
        *,
        project_id: uuid.UUID,
        task_id: uuid.UUID | None,
        agent_role: str,
        provider: str,
        model: str,
        prompt_tokens: int,
        completion_tokens: int,
        cost_usd: Decimal | None,
        status: str,
    ) -> None:
        if self._usage_recorder is None:
            return
        payload: dict[str, Any] = {
            "project_id": project_id,
            "task_id": task_id,
            "agent_role": agent_role,
            "provider": provider,
            "model": model,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "cost_usd": cost_usd,
            "status": status,
        }
        if hasattr(self._usage_recorder, "record"):
            result = self._usage_recorder.record(**payload)
        else:
            result = self._usage_recorder(**payload)
        if inspect.isawaitable(result):
            await result
