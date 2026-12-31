from dataclasses import dataclass
from decimal import Decimal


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
