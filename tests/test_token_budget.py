import uuid

import pytest

from frontman.llm.budget import BudgetedLLMClient, TokenBudgetExceeded
from frontman.llm.contracts import LLMMessage, LLMRequest, LLMResponse, MessageRole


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
