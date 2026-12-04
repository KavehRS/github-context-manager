"""Token usage and USD cost calculation for xAI Grok models."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field

USD_TICKS_PER_DOLLAR = 10_000_000_000.0


class TierRate(BaseModel):
    """Per-million-token USD pricing tier."""

    input_per_1m: float = Field(ge=0.0)
    cached_input_per_1m: float = Field(ge=0.0)
    output_per_1m: float = Field(ge=0.0)


class ModelPricing(BaseModel):
    """Pricing configuration for a single xAI model."""

    long_context_threshold_tokens: int = Field(default=200_000, ge=1)
    short_context: TierRate
    long_context: TierRate


class PricingTable(BaseModel):
    """Full pricing table loaded from `config/pricing.yaml`."""

    us_regional_multiplier: float = Field(default=1.10, ge=1.0)
    models: dict[str, ModelPricing] = Field(default_factory=dict)


DEFAULT_PRICING_TABLE = PricingTable(
    us_regional_multiplier=1.10,
    models={
        "grok-4.7": ModelPricing(
            long_context_threshold_tokens=200_000,
            short_context=TierRate(
                input_per_1m=2.00,
                cached_input_per_1m=0.50,
                output_per_1m=6.00,
            ),
            long_context=TierRate(
                input_per_1m=4.00,
                cached_input_per_1m=1.00,
                output_per_1m=12.00,
            ),
        ),
        "grok-4.6": ModelPricing(
            long_context_threshold_tokens=200_000,
            short_context=TierRate(
                input_per_1m=2.00,
                cached_input_per_1m=0.50,
                output_per_1m=6.00,
            ),
            long_context=TierRate(
                input_per_1m=4.00,
                cached_input_per_1m=1.00,
                output_per_1m=12.00,
            ),
        ),
    },
)


def load_pricing_table(path: Path | str | None = None) -> PricingTable:
    """Load pricing table from YAML, falling back to built-in defaults if absent."""
    if path is None:
        return DEFAULT_PRICING_TABLE
    pricing_path = Path(path)
    if not pricing_path.exists():
        return DEFAULT_PRICING_TABLE
    raw: Any = yaml.safe_load(pricing_path.read_text(encoding="utf-8")) or {}
    return PricingTable.model_validate(raw)


class PricingCalculator:
    """Calculates request cost from token counts, caching discounts, and regional multipliers."""

    def __init__(self, table: PricingTable, base_url: str = "https://api.x.ai/v1") -> None:
        self._table = table
        self._is_us_regional = "us.api.x.ai" in base_url.lower()

    def _resolve_model(self, model: str) -> ModelPricing:
        if model in self._table.models:
            return self._table.models[model]
        # Prefix fallback (e.g., grok-4.7-2026-11 -> grok-4.7)
        for key, pricing in self._table.models.items():
            if model.startswith(key):
                return pricing
        return DEFAULT_PRICING_TABLE.models["grok-4.7"]

    def estimate_cost_usd(
        self,
        model: str,
        input_tokens: int,
        cached_input_tokens: int,
        output_tokens: int,
    ) -> float:
        """Compute USD cost taking short/long context, cached input discount, and region into account."""
        pricing = self._resolve_model(model)
        tier = (
            pricing.long_context
            if input_tokens >= pricing.long_context_threshold_tokens
            else pricing.short_context
        )

        cached = max(0, min(cached_input_tokens, input_tokens))
        uncached_input = max(0, input_tokens - cached)

        base_cost = (
            (uncached_input / 1_000_000.0) * tier.input_per_1m
            + (cached / 1_000_000.0) * tier.cached_input_per_1m
            + (max(0, output_tokens) / 1_000_000.0) * tier.output_per_1m
        )
        multiplier = self._table.us_regional_multiplier if self._is_us_regional else 1.0
        return round(base_cost * multiplier, 8)

    @staticmethod
    def ticks_to_usd(cost_in_usd_ticks: int | float | None) -> float | None:
        """Convert xAI `cost_in_usd_ticks` (1e-10 USD units) to USD."""
        if cost_in_usd_ticks is None:
            return None
        return round(float(cost_in_usd_ticks) / USD_TICKS_PER_DOLLAR, 8)
