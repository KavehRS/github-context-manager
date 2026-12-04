"""Tests for xAI Grok token pricing, caching discounts, long-context tiers, and budget caps."""

from __future__ import annotations

import pytest

from github_context_manager.grok.client import BudgetExceededError
from github_context_manager.grok.pricing import PricingCalculator, load_pricing_table
from github_context_manager.models import TokenUsage
from github_context_manager.observability.tracker import CostAndTokenTracker


def test_grok_47_short_context_and_cache_pricing() -> None:
    table = load_pricing_table("config/pricing.yaml")
    calc = PricingCalculator(table, base_url="https://api.x.ai/v1")

    # 1M uncached input ($2.00) + 1M cached ($0.50) -> wait: total input = 200k? Let's stay below 200k
    # 100,000 total input (50,000 cached, 50,000 uncached) + 10,000 output:
    # uncached: 0.05 * 2.00 = 0.10
    # cached:   0.05 * 0.50 = 0.025
    # output:   0.01 * 6.00 = 0.06
    # total = 0.185 USD
    cost = calc.estimate_cost_usd(
        model="grok-4.7",
        input_tokens=100_000,
        cached_input_tokens=50_000,
        output_tokens=10_000,
    )
    assert cost == pytest.approx(0.185, abs=1e-6)


def test_grok_47_long_context_and_us_regional_multiplier() -> None:
    table = load_pricing_table("config/pricing.yaml")
    calc_us = PricingCalculator(table, base_url="https://us.api.x.ai/v1")

    # 200,000 input (>= 200k long context: $4/M input, $1/M cached, $12/M output), 100k cached, 10k output:
    # base = 0.1 * 4.0 + 0.1 * 1.0 + 0.01 * 12.0 = 0.4 + 0.1 + 0.12 = 0.62
    # US 1.1x = 0.682
    cost = calc_us.estimate_cost_usd(
        model="grok-4.7",
        input_tokens=200_000,
        cached_input_tokens=100_000,
        output_tokens=10_000,
    )
    assert cost == pytest.approx(0.682, abs=1e-6)


def test_ticks_to_usd_conversion() -> None:
    assert PricingCalculator.ticks_to_usd(28_896_000) == pytest.approx(0.0028896, abs=1e-8)
    assert PricingCalculator.ticks_to_usd(None) is None


def test_budget_tracker_enforces_cap() -> None:
    tracker = CostAndTokenTracker(max_cost_usd=0.05)
    tracker.assert_budget_available()
    tracker.record(
        TokenUsage(
            model="grok-4.7",
            input_tokens=1000,
            cached_input_tokens=500,
            output_tokens=200,
            total_tokens=1200,
            estimated_cost_usd=0.06,
            repository="owner/repo",
        )
    )
    with pytest.raises(BudgetExceededError):
        tracker.assert_budget_available()
