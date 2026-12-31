from decimal import Decimal

import pytest

from frontman.llm import (
    CircuitBreaker,
    CircuitBreakerOpenError,
    CircuitState,
    CostEstimate,
    CostEstimator,
    ModelPricing,
)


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
