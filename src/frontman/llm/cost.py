from collections.abc import Mapping
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

_ONE_MILLION = Decimal("1000000")
_USD_QUANTUM = Decimal("0.000001")


@dataclass(frozen=True, slots=True)
class ModelPricing:
    input_per_1m_usd: Decimal
    output_per_1m_usd: Decimal

    def __post_init__(self) -> None:
        if self.input_per_1m_usd < Decimal("0") or self.output_per_1m_usd < Decimal("0"):
            raise ValueError("Model pricing rates must be non-negative.")


@dataclass(frozen=True, slots=True)
class CostEstimate:
    cost_usd: Decimal
    pricing_known: bool
    model: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0


DEFAULT_FALLBACK_PRICING = ModelPricing(
    input_per_1m_usd=Decimal("0.50"),
    output_per_1m_usd=Decimal("0.50"),
)

DEFAULT_MODEL_PRICING: dict[str, ModelPricing] = {
    "llama-3.3-70b-versatile": ModelPricing(
        input_per_1m_usd=Decimal("0.59"),
        output_per_1m_usd=Decimal("0.79"),
    ),
    "llama-3.1-8b-instant": ModelPricing(
        input_per_1m_usd=Decimal("0.05"),
        output_per_1m_usd=Decimal("0.08"),
    ),
    "mixtral-8x7b-32768": ModelPricing(
        input_per_1m_usd=Decimal("0.24"),
        output_per_1m_usd=Decimal("0.24"),
    ),
    "llama-3.1-70b-versatile": ModelPricing(
        input_per_1m_usd=Decimal("0.59"),
        output_per_1m_usd=Decimal("0.79"),
    ),
    "mock-deterministic": ModelPricing(
        input_per_1m_usd=Decimal("0"),
        output_per_1m_usd=Decimal("0"),
    ),
}


class CostEstimator:
    def __init__(
        self,
        pricing_table: Mapping[str, ModelPricing] | None = None,
        fallback_pricing: ModelPricing = DEFAULT_FALLBACK_PRICING,
    ) -> None:
        self._pricing_table: dict[str, ModelPricing] = dict(DEFAULT_MODEL_PRICING)
        if pricing_table is not None:
            self._pricing_table.update(pricing_table)
        self._fallback_pricing = fallback_pricing

    def get_pricing(self, model: str) -> tuple[ModelPricing, bool]:
        pricing = self._pricing_table.get(model)
        if pricing is not None:
            return pricing, True
        return self._fallback_pricing, False

    def estimate_cost(
        self,
        model: str,
        prompt_tokens: int,
        completion_tokens: int,
    ) -> CostEstimate:
        if prompt_tokens < 0 or completion_tokens < 0:
            raise ValueError("Token counts must be non-negative.")

        pricing, pricing_known = self.get_pricing(model)
        input_cost = (Decimal(prompt_tokens) * pricing.input_per_1m_usd) / _ONE_MILLION
        output_cost = (Decimal(completion_tokens) * pricing.output_per_1m_usd) / _ONE_MILLION
        total_cost = (input_cost + output_cost).quantize(_USD_QUANTUM, rounding=ROUND_HALF_UP)

        return CostEstimate(
            cost_usd=total_cost,
            pricing_known=pricing_known,
            model=model,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
        )
