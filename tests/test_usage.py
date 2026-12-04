import pytest

from gcm.config import BudgetConfig, ModelPricing
from gcm.errors import BudgetExceededError
from gcm.llm.usage import TokenUsage, UsageTracker, compute_cost, estimate_tokens

PRICING = ModelPricing(input=2.0, cached_input=0.5, output=6.0, long_context_threshold=200_000,
                       long_input=4.0, long_cached_input=1.0, long_output=12.0)


def test_usage_from_responses_api():
    usage = TokenUsage.from_api({"input_tokens": 100, "input_tokens_details": {"cached_tokens": 40},
                                 "output_tokens": 50, "output_tokens_details": {"reasoning_tokens": 20}})
    assert (usage.input_tokens, usage.cached_input_tokens, usage.output_tokens, usage.reasoning_tokens) == (
        100, 40, 50, 20)


def test_usage_from_chat_completions_counts_reasoning_as_output():
    usage = TokenUsage.from_api({"prompt_tokens": 100, "completion_tokens": 50,
                                 "completion_tokens_details": {"reasoning_tokens": 30}})
    assert usage.output_tokens == 80


def test_cost_standard_and_long_context():
    standard = compute_cost(TokenUsage(input_tokens=100_000, cached_input_tokens=20_000, output_tokens=10_000),
                            PRICING)
    assert standard == pytest.approx(0.08 * 2.0 + 0.02 * 0.5 + 0.01 * 6.0)
    long = compute_cost(TokenUsage(input_tokens=300_000, output_tokens=10_000), PRICING)
    assert long == pytest.approx(0.3 * 4.0 + 0.01 * 12.0)
    assert compute_cost(TokenUsage(input_tokens=10), None) == 0.0


def test_estimate_tokens_counts_utf8_bytes():
    assert estimate_tokens("abcd") == 1
    assert estimate_tokens("سلام") == 2


def test_budget_enforcement():
    tracker = UsageTracker(BudgetConfig(max_tokens_per_run=50_000, max_cost_usd_per_run=0.10,
                                        max_cost_usd_per_repo=0.05), {"grok-4.7": PRICING})
    tracker.check("a/b", "grok-4.7", 5_000, 2_000)
    tracker.record("a/b", "grok-4.7", "memory", TokenUsage(input_tokens=10_000, output_tokens=2_000))
    assert tracker.repo_cost("a/b") == pytest.approx(0.032)
    with pytest.raises(BudgetExceededError, match="Per-repository"):
        tracker.check("a/b", "grok-4.7", 5_000, 2_000)
    with pytest.raises(BudgetExceededError, match="token budget"):
        tracker.check("c/d", "grok-4.7", 40_000, 2_000)
    summary = tracker.summary()
    assert summary["calls"] == 1 and summary["by_repository"]["a/b"] == pytest.approx(0.032)


def test_model_alias_pricing_fallback():
    tracker = UsageTracker(BudgetConfig(), {"grok-4.7": PRICING})
    assert tracker.price_for("grok-4.7-latest") is PRICING
    assert tracker.price_for("other") is None
