import uuid
from decimal import Decimal
from typing import Any

import pytest

from frontman.llm.budget import (
    BudgetedLLMClient,
    TokenBudgetExceeded,
)
from frontman.llm.circuit_breaker import CircuitBreaker, CircuitBreakerOpenError
from frontman.llm.contracts import LLMMessage, LLMRequest, LLMResponse, MessageRole
from frontman.llm.cost import CostEstimator
from frontman.llm.errors import LLMServerError


class _InMemoryBudgetStore:
    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.used = 0
        self.reservations: dict[uuid.UUID, int] = {}

    def reserve(
        self, *, project_id: uuid.UUID, task_id: uuid.UUID | None, estimated_tokens: int
    ) -> uuid.UUID:
        if self.used + sum(self.reservations.values()) + estimated_tokens > self.limit:
            raise TokenBudgetExceeded("Token budget exceeded")
        rid = uuid.uuid4()
        self.reservations[rid] = estimated_tokens
        return rid

    def reconcile(
        self, *, reservation_id: uuid.UUID, actual_tokens: int, usage_estimated: bool
    ) -> None:
        self.reservations.pop(reservation_id, None)
        self.used += actual_tokens

    def release(self, *, reservation_id: uuid.UUID) -> None:
        self.reservations.pop(reservation_id, None)


class _FakeProvider:
    async def complete(self, request: LLMRequest) -> LLMResponse:
        return LLMResponse(
            content="done",
            provider="groq",
            model="llama-3.3-70b-versatile",
            prompt_tokens=20,
            completion_tokens=10,
            total_tokens=30,
            usage_estimated=False,
        )


@pytest.mark.asyncio
async def test_budget_reservation_and_circuit_breaker() -> None:
    store = _InMemoryBudgetStore(limit=200)
    client = BudgetedLLMClient(provider=_FakeProvider(), store=store)
    req = LLMRequest(
        messages=[LLMMessage(role=MessageRole.USER, content="hello")],
        max_tokens=100,
    )

    project_id = uuid.uuid4()
    resp = await client.complete(req, project_id=project_id)
    assert resp.total_tokens == 30
    assert store.used == 30
    assert store.reservations == {}

    big_req = LLMRequest(
        messages=[LLMMessage(role=MessageRole.USER, content="hello")],
        max_tokens=500,
    )
    with pytest.raises(TokenBudgetExceeded):
        await client.complete(big_req, project_id=project_id)


class _RecordingHook:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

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
    ) -> None:
        self.events.append(
            {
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
        )


class _FailingProvider:
    provider_name = "groq"

    async def complete(self, request: LLMRequest) -> LLMResponse:
        raise LLMServerError("upstream down", provider="groq")


@pytest.mark.asyncio
async def test_budgeted_client_records_cost_and_releases_on_failure() -> None:
    store = _InMemoryBudgetStore(limit=500)
    recorder = _RecordingHook()
    breaker = CircuitBreaker(failure_threshold=1, recovery_timeout_seconds=60.0)
    client = BudgetedLLMClient(
        provider=_FakeProvider(),
        store=store,
        cost_estimator=CostEstimator(),
        usage_recorder=recorder,
        circuit_breaker=breaker,
    )
    project_id = uuid.uuid4()
    task_id = uuid.uuid4()
    req = LLMRequest(
        messages=[LLMMessage(role=MessageRole.USER, content="plan project")],
        max_tokens=50,
        metadata={"agent_role": "planner", "task_id": str(task_id)},
    )

    await client.complete(req, project_id=project_id)
    assert len(recorder.events) == 1
    evt = recorder.events[0]
    assert evt["project_id"] == project_id
    assert evt["task_id"] == task_id
    assert evt["agent_role"] == "planner"
    assert evt["provider"] == "groq"
    assert evt["model"] == "llama-3.3-70b-versatile"
    assert evt["prompt_tokens"] == 20
    assert evt["completion_tokens"] == 10
    assert evt["cost_usd"] == Decimal("0.000020")
    assert evt["status"] == "succeeded"

    failing_client = BudgetedLLMClient(
        provider=_FailingProvider(),
        store=store,
        usage_recorder=recorder,
        circuit_breaker=breaker,
    )
    with pytest.raises(LLMServerError):
        await failing_client.complete(req, project_id=project_id)
    assert store.reservations == {}
    assert recorder.events[-1]["status"] == "failed"

    with pytest.raises(CircuitBreakerOpenError):
        await failing_client.complete(req, project_id=project_id)
    assert store.reservations == {}
