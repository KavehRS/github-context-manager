"""Cumulative token usage and cost budget tracker."""

from __future__ import annotations

from github_context_manager.grok.client import BudgetExceededError
from github_context_manager.models import TokenUsage


class CostAndTokenTracker:
    """Tracks token consumption and USD spend across repositories with hard budget enforcement."""

    def __init__(self, max_cost_usd: float) -> None:
        self._max_cost_usd = max_cost_usd
        self._entries: list[TokenUsage] = []

    @property
    def max_cost_usd(self) -> float:
        return self._max_cost_usd

    @property
    def entries(self) -> list[TokenUsage]:
        return list(self._entries)

    @property
    def total_input_tokens(self) -> int:
        return sum(e.input_tokens for e in self._entries)

    @property
    def total_cached_tokens(self) -> int:
        return sum(e.cached_input_tokens for e in self._entries)

    @property
    def total_output_tokens(self) -> int:
        return sum(e.output_tokens for e in self._entries)

    @property
    def total_cost_usd(self) -> float:
        return round(
            sum(
                e.api_reported_cost_usd if e.api_reported_cost_usd is not None else e.estimated_cost_usd
                for e in self._entries
            ),
            8,
        )

    def assert_budget_available(self) -> None:
        """Raise BudgetExceededError if cumulative spend has reached or exceeded the cap."""
        if self.total_cost_usd >= self._max_cost_usd:
            raise BudgetExceededError(
                f"Run cost budget exceeded: spent ${self.total_cost_usd:.6f} >= "
                f"max_cost_usd_per_run=${self._max_cost_usd:.2f}."
            )

    def record(self, usage: TokenUsage) -> None:
        """Record a TokenUsage entry and verify the budget cap."""
        self._entries.append(usage)

    def repository_cost(self, repository: str) -> float:
        return round(
            sum(
                e.api_reported_cost_usd if e.api_reported_cost_usd is not None else e.estimated_cost_usd
                for e in self._entries
                if e.repository == repository
            ),
            8,
        )
