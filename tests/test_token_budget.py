import uuid
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import Integer, String
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from frontman.llm.budget import (
    BudgetedLLMClient,
    SQLTokenBudgetStore,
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


class _TestBase(DeclarativeBase):
    pass


class _FakeReservation(_TestBase):
    __tablename__ = "fake_token_budget_reservations"

    id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    project_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True))
    task_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    estimated_tokens: Mapped[int] = mapped_column(Integer)
    actual_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(String(32))


class _FakeProject:
    def __init__(self, project_id: uuid.UUID, token_budget: int) -> None:
        self.id = project_id
        self.token_budget = token_budget


class _FakeTask:
    def __init__(self, task_id: uuid.UUID, token_budget: int) -> None:
        self.id = task_id
        self.token_budget = token_budget


class _FakeSession:
    def __init__(
        self,
        *,
        projects: dict[uuid.UUID, _FakeProject],
        tasks: dict[uuid.UUID, _FakeTask],
        reservations: dict[uuid.UUID, _FakeReservation],
        usage_totals: dict[uuid.UUID, int],
    ) -> None:
        self._projects = projects
        self._tasks = tasks
        self._reservations = reservations
        self._usage_totals = usage_totals
        self.committed = False
        self.rolled_back = False
        self.closed = False

    def scalar(self, stmt: Any) -> Any:
        sql = str(stmt)
        params = stmt.compile().params
        if "FROM projects" in sql:
            pid = next((v for v in params.values() if isinstance(v, uuid.UUID)), None)
            return self._projects.get(pid) if pid is not None else None
        if "FROM tasks" in sql:
            tid = next((v for v in params.values() if isinstance(v, uuid.UUID)), None)
            return self._tasks.get(tid) if tid is not None else None
        if "FROM token_usage" in sql:
            target_id = next((v for v in params.values() if isinstance(v, uuid.UUID)), None)
            return self._usage_totals.get(target_id, 0) if target_id is not None else 0
        if "FROM fake_token_budget_reservations" in sql:
            target_id = next((v for v in params.values() if isinstance(v, uuid.UUID)), None)
            is_task = "task_id =" in sql
            want_status = "reconciled" if "actual_tokens" in sql else "reserved"
            total = 0
            for res in self._reservations.values():
                if res.status != want_status:
                    continue
                if is_task and res.task_id != target_id:
                    continue
                if not is_task and res.project_id != target_id:
                    continue
                val = res.actual_tokens if want_status == "reconciled" else res.estimated_tokens
                total += val or 0
            return total
        return 0

    def add(self, obj: _FakeReservation) -> None:
        self._reservations[obj.id] = obj

    def get(self, model: type[Any], ident: uuid.UUID) -> _FakeReservation | None:
        _ = model
        return self._reservations.get(ident)

    def flush(self) -> None:
        return None

    def commit(self) -> None:
        self.committed = True

    def rollback(self) -> None:
        self.rolled_back = True

    def close(self) -> None:
        self.closed = True


def test_sql_token_budget_store_reserve_reconcile_and_release() -> None:
    project_id = uuid.uuid4()
    task_id = uuid.uuid4()
    projects = {project_id: _FakeProject(project_id, token_budget=200)}
    tasks = {task_id: _FakeTask(task_id, token_budget=120)}
    reservations: dict[uuid.UUID, _FakeReservation] = {}
    usage_totals: dict[uuid.UUID, int] = {}
    sessions: list[_FakeSession] = []

    def session_factory() -> _FakeSession:
        sess = _FakeSession(
            projects=projects,
            tasks=tasks,
            reservations=reservations,
            usage_totals=usage_totals,
        )
        sessions.append(sess)
        return sess

    store = SQLTokenBudgetStore(session_factory, reservation_model=_FakeReservation)

    rid1 = store.reserve(project_id=project_id, task_id=task_id, estimated_tokens=80)
    assert reservations[rid1].status == "reserved"
    assert sessions[-1].committed is True
    assert sessions[-1].closed is True

    # Per-task budget (120) blocks second 50-token reservation (80 + 50 > 120)
    with pytest.raises(TokenBudgetExceeded):
        store.reserve(project_id=project_id, task_id=task_id, estimated_tokens=50)
    assert sessions[-1].rolled_back is True
    assert sessions[-1].closed is True

    # Reconcile first reservation to 40 actual tokens -> task has 80 left, project has 160 left
    store.reconcile(reservation_id=rid1, actual_tokens=40, usage_estimated=False)
    assert reservations[rid1].status == "reconciled"
    assert reservations[rid1].actual_tokens == 40

    rid2 = store.reserve(project_id=project_id, task_id=task_id, estimated_tokens=70)
    assert reservations[rid2].status == "reserved"

    store.release(reservation_id=rid2)
    assert reservations[rid2].status == "released"

    # Project budget (200 - 40 used = 160 remaining) rejects 170-token project reservation
    with pytest.raises(TokenBudgetExceeded):
        store.reserve(project_id=project_id, task_id=None, estimated_tokens=170)
