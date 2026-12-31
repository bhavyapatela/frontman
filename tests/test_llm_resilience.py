import asyncio
from decimal import Decimal
from enum import StrEnum
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import groq
import httpx
import pytest
from pydantic import BaseModel, Field, SecretStr

from frontman.agents.architect import _ArchitectPayload
from frontman.agents.implementer import _ImplementerPayload
from frontman.agents.planner import _PlannerPayload
from frontman.agents.task_planner import _TaskPlanPayload
from frontman.llm import (
    BudgetedLLMClient,
    CircuitBreaker,
    CircuitBreakerOpenError,
    CircuitState,
    CostEstimate,
    CostEstimator,
    DeterministicMockProvider,
    GroqAdapter,
    LLMInvalidResponseError,
    LLMMessage,
    LLMProvider,
    LLMRequest,
    LLMServerError,
    MessageRole,
    ModelPricing,
    TokenBudgetExceeded,
    complete_with_repair,
    extract_json_payload,
    validate_structured_output,
)
from frontman.llm.circuit_breaker import CircuitBreakerSnapshot


def test_cost_estimator_groq_known_models_and_mock() -> None:
    estimator = CostEstimator()

    llama70b = estimator.estimate_cost("llama-3.3-70b-versatile", 1_000_000, 1_000_000)
    assert isinstance(llama70b, CostEstimate)
    assert llama70b.pricing_known is True
    assert llama70b.cost_usd == Decimal("1.380000")

    llama8b = estimator.estimate_cost("llama-3.1-8b-instant", 500_000, 250_000)
    assert llama8b.pricing_known is True
    assert llama8b.cost_usd == Decimal("0.045000")

    mixtral = estimator.estimate_cost("mixtral-8x7b-32768", 100_000, 100_000)
    assert mixtral.pricing_known is True
    assert mixtral.cost_usd == Decimal("0.048000")

    llama31_70b = estimator.estimate_cost("llama-3.1-70b-versatile", 1_000_000, 0)
    assert llama31_70b.pricing_known is True
    assert llama31_70b.cost_usd == Decimal("0.590000")

    mock_cost = estimator.estimate_cost("mock-deterministic", 10_000, 5_000)
    assert mock_cost.pricing_known is True
    assert mock_cost.cost_usd == Decimal("0.000000")


def test_cost_estimator_unknown_model_uses_fallback_and_custom_override() -> None:
    estimator = CostEstimator(
        pricing_table={
            "custom-model": ModelPricing(
                input_per_1m_usd=Decimal("2.00"),
                output_per_1m_usd=Decimal("4.00"),
            )
        }
    )

    unknown = estimator.estimate_cost("unlisted-model", 1_000_000, 1_000_000)
    assert unknown.pricing_known is False
    assert unknown.cost_usd == Decimal("1.000000")

    custom = estimator.estimate_cost("custom-model", 250_000, 500_000)
    assert custom.pricing_known is True
    assert custom.cost_usd == Decimal("2.500000")

    with pytest.raises(ValueError):
        estimator.estimate_cost("llama-3.3-70b-versatile", -1, 10)


@pytest.mark.asyncio
async def test_circuit_breaker_transitions_and_cooldown_probe() -> None:
    now = 10.0

    def clock() -> float:
        return now

    breaker = CircuitBreaker(
        failure_threshold=3,
        recovery_timeout_seconds=20.0,
        clock=clock,
        provider_name="groq",
    )

    async def succeed() -> str:
        return "ok"

    async def fail() -> str:
        raise RuntimeError("boom")

    assert breaker.state == CircuitState.CLOSED
    assert await breaker.call(succeed) == "ok"

    for _ in range(2):
        with pytest.raises(RuntimeError):
            await breaker.call(fail)
    assert breaker.state == CircuitState.CLOSED
    assert breaker.failure_count == 2

    # Success resets failure counter while closed
    assert await breaker.call(succeed) == "ok"
    assert breaker.failure_count == 0

    for _ in range(3):
        with pytest.raises(RuntimeError):
            await breaker.call(fail)
    assert breaker.state == CircuitState.OPEN

    with pytest.raises(CircuitBreakerOpenError) as exc_info:
        await breaker.call(succeed)
    assert exc_info.value.retryable is True
    assert exc_info.value.retry_after == pytest.approx(20.0)

    # Cooldown elapses -> HALF_OPEN; failed probe trips back to OPEN
    now = 30.0
    assert breaker.state == CircuitState.HALF_OPEN
    with pytest.raises(RuntimeError):
        await breaker.call(fail)
    assert breaker.state == CircuitState.OPEN

    # Second cooldown elapses -> HALF_OPEN; successful probe resets to CLOSED
    now = 55.0
    assert breaker.state == CircuitState.HALF_OPEN
    assert await breaker.call(succeed) == "ok"
    assert breaker.state == CircuitState.CLOSED
    assert breaker.failure_count == 0


class _StructuredSample(BaseModel):
    title: str = Field(min_length=1)
    count: int = Field(gt=0)


def test_extract_json_payload_handles_fences_and_surrounding_prose() -> None:
    fenced = 'Sure! Here is the JSON:\n```json\n{"title": "hello } world", "count": 2}\n```\nDone.'
    assert extract_json_payload(fenced) == '{"title": "hello } world", "count": 2}'

    prose = 'Output follows: [{"a": 1}, {"a": 2}] -- end.'
    assert extract_json_payload(prose) == '[{"a": 1}, {"a": 2}]'

    parsed = validate_structured_output(fenced, _StructuredSample, provider="mock")
    assert parsed.title == "hello } world"
    assert parsed.count == 2


@pytest.mark.asyncio
async def test_complete_with_repair_recovers_and_bounds_retries() -> None:
    provider = DeterministicMockProvider(
        responses=[
            '{"title": "", "count": -1}',
            '```json\n{"title": "repaired", "count": 3}\n```',
        ]
    )
    req = LLMRequest(
        messages=[LLMMessage(role=MessageRole.USER, content="generate sample")],
        response_schema=_StructuredSample,
    )

    repaired = await complete_with_repair(provider, req, max_repairs=1)
    assert isinstance(repaired.parsed, _StructuredSample)
    assert repaired.parsed.title == "repaired"
    assert repaired.parsed.count == 3
    assert len(provider.requests) == 2
    assert "Validation" in provider.requests[1].messages[-1].content or (
        "validation" in provider.requests[1].messages[-1].content
    )

    exhausted_provider = DeterministicMockProvider(
        responses=["bad json", "still bad json", '{"title": "never reached", "count": 1}']
    )
    with pytest.raises(LLMInvalidResponseError):
        await complete_with_repair(exhausted_provider, req, max_repairs=1)
    assert len(exhausted_provider.requests) == 2


class _DeliveryPayload(BaseModel):
    summary: str
    highlights: list[str]
    recommendations: list[str]


class _SamplePriority(StrEnum):
    LOW = "low"
    HIGH = "high"


class _NestedArbitraryModel(BaseModel):
    name: str = Field(min_length=3)
    priority: _SamplePriority
    retries: int = Field(ge=2)
    tags: list[str] = Field(min_length=1)


@pytest.mark.asyncio
async def test_deterministic_mock_provider_synthesizes_agent_and_arbitrary_schemas() -> None:
    provider = DeterministicMockProvider()
    assert isinstance(provider, LLMProvider)

    for schema in (
        _PlannerPayload,
        _ArchitectPayload,
        _TaskPlanPayload,
        _ImplementerPayload,
        _DeliveryPayload,
        _NestedArbitraryModel,
    ):
        req = LLMRequest(
            messages=[LLMMessage(role=MessageRole.USER, content=f"build {schema.__name__}")],
            response_schema=schema,
        )
        resp = await provider.complete(req)
        assert resp.provider == "mock"
        assert resp.model == "mock-deterministic"
        assert resp.usage_estimated is False
        assert isinstance(resp.parsed, schema)


@pytest.mark.asyncio
async def test_deterministic_mock_provider_fault_injection_and_queue() -> None:
    provider = DeterministicMockProvider()
    provider.fail_next(LLMServerError("simulated outage", provider="mock"))
    provider.enqueue("custom-ok")

    req = LLMRequest(messages=[LLMMessage(role=MessageRole.USER, content="ping")])
    with pytest.raises(LLMServerError):
        await provider.complete(req)

    resp = await provider.complete(req)
    assert resp.content == "custom-ok"


@pytest.mark.asyncio
async def test_circuit_breaker_snapshot_telemetry_and_in_flight_probe() -> None:
    now = 50.0

    def clock() -> float:
        return now

    breaker = CircuitBreaker(
        failure_threshold=2,
        recovery_timeout_seconds=10.0,
        clock=clock,
        provider_name="groq",
    )

    initial = breaker.snapshot()
    assert isinstance(initial, CircuitBreakerSnapshot)
    assert initial.provider_name == "groq"
    assert initial.state == CircuitState.CLOSED
    assert initial.failure_count == 0
    assert initial.failure_threshold == 2
    assert initial.recovery_timeout_seconds == 10.0
    assert initial.half_open_in_flight is False

    async def fail() -> str:
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        await breaker.call(fail)
    assert breaker.snapshot().failure_count == 1
    assert breaker.snapshot().state == CircuitState.CLOSED

    with pytest.raises(RuntimeError):
        await breaker.call(fail)
    open_snap = breaker.snapshot()
    assert open_snap.state == CircuitState.OPEN
    assert open_snap.failure_count == 2
    assert open_snap.half_open_in_flight is False

    # Move past cooldown into HALF_OPEN and hold an in-flight probe
    now = 61.0
    probe_started = asyncio.Event()
    release_probe = asyncio.Event()

    async def slow_probe() -> str:
        probe_started.set()
        await release_probe.wait()
        return "probe-ok"

    probe_task = asyncio.create_task(breaker.call(slow_probe))
    await probe_started.wait()

    in_flight_snap = breaker.snapshot()
    assert in_flight_snap.state == CircuitState.HALF_OPEN
    assert in_flight_snap.half_open_in_flight is True

    with pytest.raises(CircuitBreakerOpenError):
        await breaker.call(slow_probe)

    release_probe.set()
    assert await probe_task == "probe-ok"

    closed_snap = breaker.snapshot()
    assert closed_snap.state == CircuitState.CLOSED
    assert closed_snap.failure_count == 0
    assert closed_snap.half_open_in_flight is False


class _ResilienceBudgetStore:
    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.used = 0
        self.reservations: dict[Any, int] = {}
        self.released_count = 0
        self.reconciled_count = 0

    def reserve(self, *, project_id: Any, task_id: Any, estimated_tokens: int) -> Any:
        _ = (project_id, task_id)
        if self.used + sum(self.reservations.values()) + estimated_tokens > self.limit:
            raise TokenBudgetExceeded("Budget exceeded")
        rid = uuid4()
        self.reservations[rid] = estimated_tokens
        return rid

    def reconcile(self, *, reservation_id: Any, actual_tokens: int, usage_estimated: bool) -> None:
        _ = usage_estimated
        self.reservations.pop(reservation_id, None)
        self.used += actual_tokens
        self.reconciled_count += 1

    def release(self, *, reservation_id: Any) -> None:
        if reservation_id in self.reservations:
            self.reservations.pop(reservation_id)
            self.released_count += 1


@pytest.mark.asyncio
async def test_groq_adapter_single_call_circuit_breaker_and_budgeted_client_integration() -> None:
    now = 100.0

    def clock() -> float:
        return now

    http_req = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
    http_resp = httpx.Response(503, request=http_req)
    server_err = groq.InternalServerError("outage", response=http_resp, body=None)

    outcomes: list[Any] = [
        server_err,
        server_err,
        server_err,
        server_err,
        SimpleNamespace(
            model="llama-3.3-70b-versatile",
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(content="recovered"),
                    finish_reason="stop",
                )
            ],
            usage=SimpleNamespace(prompt_tokens=12, completion_tokens=8, total_tokens=20),
        ),
    ]
    calls: list[dict[str, Any]] = []

    class _Completions:
        async def create(self, **kwargs: Any) -> Any:
            calls.append(kwargs)
            outcome = outcomes.pop(0)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

    async def no_sleep(_: float) -> None:
        return None

    breaker = CircuitBreaker(
        failure_threshold=2,
        recovery_timeout_seconds=15.0,
        clock=clock,
        provider_name="groq",
    )
    adapter = GroqAdapter(
        api_key=SecretStr("secret-key"),
        max_retries=1,
        client=SimpleNamespace(chat=SimpleNamespace(completions=_Completions())),
        sleep_fn=no_sleep,
        circuit_breaker=breaker,
    )
    assert adapter.circuit_breaker is breaker

    store = _ResilienceBudgetStore(limit=500)
    recorded_statuses: list[str] = []

    def record_usage(**payload: Any) -> None:
        recorded_statuses.append(str(payload["status"]))

    client = BudgetedLLMClient(
        provider=adapter,
        store=store,
        usage_recorder=record_usage,
    )
    req = LLMRequest(
        messages=[LLMMessage(role=MessageRole.USER, content="hello")],
        max_tokens=50,
    )
    project_id = uuid4()

    # First call fails after 1 retry (2 client calls), counting as 1 breaker failure
    with pytest.raises(LLMServerError):
        await client.complete(req, project_id=project_id)
    assert len(calls) == 2
    assert breaker.snapshot().failure_count == 1
    assert breaker.snapshot().state == CircuitState.CLOSED
    assert store.reservations == {}
    assert store.released_count == 1

    # Second call fails after 1 retry (2 more client calls), tripping breaker to OPEN
    with pytest.raises(LLMServerError):
        await client.complete(req, project_id=project_id)
    assert len(calls) == 4
    assert breaker.snapshot().state == CircuitState.OPEN
    assert store.reservations == {}
    assert store.released_count == 2

    # Third call while OPEN fails fast without hitting Groq client and releases reservation
    with pytest.raises(CircuitBreakerOpenError):
        await client.complete(req, project_id=project_id)
    assert len(calls) == 4
    assert store.reservations == {}
    assert store.released_count == 3

    # Cooldown elapses -> HALF_OPEN probe succeeds, recovers breaker, reconciles tokens
    now = 116.0
    assert breaker.snapshot().state == CircuitState.HALF_OPEN
    resp = await client.complete(req, project_id=project_id)
    assert resp.content == "recovered"
    assert len(calls) == 5
    assert breaker.snapshot().state == CircuitState.CLOSED
    assert breaker.snapshot().failure_count == 0
    assert store.used == 20
    assert store.reconciled_count == 1
    assert recorded_statuses == ["failed", "failed", "failed", "succeeded"]
