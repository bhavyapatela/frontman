from decimal import Decimal

import pytest

from frontman.llm import CostEstimate, CostEstimator, ModelPricing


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
