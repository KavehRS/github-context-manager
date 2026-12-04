"""Token accounting, cost calculation, and budget enforcement."""

from __future__ import annotations

import math
import threading
from dataclasses import asdict, dataclass, field

from gcm.config import BudgetConfig, ModelPricing
from gcm.errors import BudgetExceededError


def estimate_tokens(text: str) -> int:
    """Conservative token estimate (UTF-8 bytes / 4) used for budgeting before a request."""
    return math.ceil(len(text.encode("utf-8")) / 4)


@dataclass
class TokenUsage:
    input_tokens: int = 0
    cached_input_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens

    @classmethod
    def from_api(cls, usage: dict | None) -> TokenUsage:
        usage = usage or {}
        if "input_tokens" in usage:  # Responses API shape
            details = usage.get("input_tokens_details") or {}
            out_details = usage.get("output_tokens_details") or {}
            return cls(
                input_tokens=int(usage.get("input_tokens") or 0),
                cached_input_tokens=int(details.get("cached_tokens") or 0),
                output_tokens=int(usage.get("output_tokens") or 0),
                reasoning_tokens=int(out_details.get("reasoning_tokens") or 0),
            )
        # Chat Completions shape: reasoning tokens are reported separately from completion tokens.
        details = usage.get("prompt_tokens_details") or {}
        out_details = usage.get("completion_tokens_details") or {}
        reasoning = int(out_details.get("reasoning_tokens") or 0)
        return cls(
            input_tokens=int(usage.get("prompt_tokens") or 0),
            cached_input_tokens=int(details.get("cached_tokens") or 0),
            output_tokens=int(usage.get("completion_tokens") or 0) + reasoning,
            reasoning_tokens=reasoning,
        )

    def __add__(self, other: TokenUsage) -> TokenUsage:
        return TokenUsage(
            self.input_tokens + other.input_tokens,
            self.cached_input_tokens + other.cached_input_tokens,
            self.output_tokens + other.output_tokens,
            self.reasoning_tokens + other.reasoning_tokens,
        )


def compute_cost(usage: TokenUsage, pricing: ModelPricing | None) -> float:
    if pricing is None:
        return 0.0
    long = bool(pricing.long_context_threshold and usage.input_tokens >= pricing.long_context_threshold)
    input_rate = (pricing.long_input if long and pricing.long_input is not None else pricing.input)
    output_rate = (pricing.long_output if long and pricing.long_output is not None else pricing.output)
    cached_rate = pricing.long_cached_input if long and pricing.long_cached_input is not None else pricing.cached_input
    if cached_rate is None:
        cached_rate = input_rate
    cached = min(usage.cached_input_tokens, usage.input_tokens)
    uncached = usage.input_tokens - cached
    return (uncached * input_rate + cached * cached_rate + usage.output_tokens * output_rate) / 1_000_000


@dataclass
class UsageRecord:
    repo: str
    model: str
    purpose: str
    usage: TokenUsage
    cost_usd: float
    response_id: str | None = None


@dataclass
class UsageTracker:
    budget: BudgetConfig
    pricing: dict[str, ModelPricing]
    records: list[UsageRecord] = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def price_for(self, model: str) -> ModelPricing | None:
        if model in self.pricing:
            return self.pricing[model]
        # Dated or aliased releases (e.g. "grok-4.7-latest") fall back to their family pricing.
        candidates = [name for name in self.pricing if model.startswith(name)]
        return self.pricing[max(candidates, key=len)] if candidates else None

    @property
    def total(self) -> TokenUsage:
        total = TokenUsage()
        for record in self.records:
            total = total + record.usage
        return total

    @property
    def total_cost(self) -> float:
        return sum(r.cost_usd for r in self.records)

    def repo_cost(self, repo: str) -> float:
        return sum(r.cost_usd for r in self.records if r.repo == repo)

    def check(self, repo: str, model: str, estimated_input: int, max_output: int) -> float:
        """Raise BudgetExceededError if the worst-case cost of the next call would break a budget."""
        projected = compute_cost(TokenUsage(input_tokens=estimated_input, output_tokens=max_output),
                                 self.price_for(model))
        with self._lock:
            if self.total.total_tokens + estimated_input + max_output > self.budget.max_tokens_per_run:
                raise BudgetExceededError("Run token budget exhausted (budget.max_tokens_per_run)")
            if self.total_cost + projected > self.budget.max_cost_usd_per_run:
                raise BudgetExceededError(
                    f"Run cost budget would be exceeded: ${self.total_cost:.4f} spent + ${projected:.4f} projected"
                    f" > ${self.budget.max_cost_usd_per_run:.2f}"
                )
            if self.repo_cost(repo) + projected > self.budget.max_cost_usd_per_repo:
                raise BudgetExceededError(
                    f"Per-repository cost budget would be exceeded (${projected:.4f} projected"
                    f" > ${self.budget.max_cost_usd_per_repo:.2f})"
                )
        return projected

    def record(self, repo: str, model: str, purpose: str, usage: TokenUsage,
               response_id: str | None = None) -> UsageRecord:
        record = UsageRecord(repo, model, purpose, usage, compute_cost(usage, self.price_for(model)), response_id)
        with self._lock:
            self.records.append(record)
        return record

    def summary(self) -> dict:
        total = self.total
        return {
            "calls": len(self.records),
            "input_tokens": total.input_tokens,
            "cached_input_tokens": total.cached_input_tokens,
            "output_tokens": total.output_tokens,
            "reasoning_tokens": total.reasoning_tokens,
            "total_tokens": total.total_tokens,
            "cost_usd": round(self.total_cost, 6),
            "by_repository": {
                repo: round(self.repo_cost(repo), 6) for repo in sorted({r.repo for r in self.records})
            },
            "budget": asdict(self.budget),
        }
