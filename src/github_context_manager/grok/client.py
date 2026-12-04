"""Official xAI Grok Responses API client (`POST /v1/responses`)."""

from __future__ import annotations

import json
import os
import random
import time
from dataclasses import dataclass
from typing import Any, TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from github_context_manager.config import GrokConfig
from github_context_manager.grok.pricing import PricingCalculator, load_pricing_table
from github_context_manager.models import TokenUsage

T = TypeVar("T", bound=BaseModel)

RETRYABLE_STATUS_CODES: frozenset[int] = frozenset({408, 429, 500, 502, 503, 504})


class GrokAPIError(RuntimeError):
    """Base error for xAI Grok API failures."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        self.status_code = status_code
        super().__init__(message)


class GrokAuthError(GrokAPIError):
    """Raised when `XAI_API_KEY` is missing or rejected by xAI."""


class GrokRateLimitError(GrokAPIError):
    """Raised when xAI rate limits persist beyond configured retries."""


class GrokSchemaError(GrokAPIError):
    """Raised when structured output does not conform to the expected schema."""


class BudgetExceededError(RuntimeError):
    """Raised when cumulative run spend would exceed `max_cost_usd_per_run`."""


@dataclass(frozen=True)
class GrokResponse:
    """Parsed response returned by the xAI Responses API."""

    response_id: str
    model: str
    text: str
    usage: TokenUsage
    status: str


class GrokClient:
    """HTTP client for xAI's official Responses API (`POST /v1/responses`).

    Features:
    - Auth via `XAI_API_KEY` environment variable (never stored in code or config).
    - Strict JSON Schema structured outputs (`text.format` with `strict: true`).
    - Automatic prompt caching routing via `prompt_cache_key` + `x-grok-conv-id`.
    - Zero-data-retention default (`store: false`).
    - Exponential backoff retries honoring `Retry-After`.
    - Token usage accounting and USD cost tracking.
    """

    def __init__(
        self,
        config: GrokConfig,
        api_key: str | None = None,
        http_client: httpx.Client | None = None,
        sleep_fn: Any = None,
    ) -> None:
        resolved_key = api_key if api_key is not None else os.environ.get("XAI_API_KEY", "").strip()
        if not resolved_key:
            raise GrokAuthError("XAI_API_KEY environment variable is required to call the xAI Grok API.")
        self._api_key = resolved_key
        self._config = config
        self._pricing = PricingCalculator(
            load_pricing_table(config.pricing_file),
            base_url=config.base_url,
        )
        self._owns_client = http_client is None
        self._http = http_client or httpx.Client(
            base_url=config.base_url,
            timeout=httpx.Timeout(
                timeout=config.timeout_seconds,
                connect=config.connect_timeout_seconds,
            ),
            headers={
                "Authorization": f"Bearer {self._api_key}",
                "Content-Type": "application/json",
                "User-Agent": "github-context-manager/0.1.0",
            },
        )
        self._sleep = sleep_fn or time.sleep

    def close(self) -> None:
        if self._owns_client:
            self._http.close()

    def __enter__(self) -> GrokClient:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def _build_payload(
        self,
        system_prompt: str,
        user_prompt: str,
        schema_name: str | None = None,
        json_schema: dict[str, Any] | None = None,
        prompt_cache_key: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": self._config.model,
            "input": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "max_output_tokens": self._config.max_output_tokens,
            "store": self._config.store_responses,
        }
        if self._config.reasoning_effort is not None:
            payload["reasoning"] = {"effort": self._config.reasoning_effort}
        if self._config.enable_prompt_caching and prompt_cache_key:
            payload["prompt_cache_key"] = prompt_cache_key
        if json_schema is not None and schema_name is not None:
            payload["text"] = {
                "format": {
                    "type": "json_schema",
                    "name": schema_name,
                    "strict": True,
                    "schema": json_schema,
                }
            }
        return payload

    def _extract_output_text(self, body: dict[str, Any]) -> str:
        # Responses API may expose top-level `output_text` or nested `output[].content[].text`.
        top_text = body.get("output_text")
        if isinstance(top_text, str) and top_text.strip():
            return top_text

        parts: list[str] = []
        output_items = body.get("output", [])
        if isinstance(output_items, list):
            for item in output_items:
                if not isinstance(item, dict):
                    continue
                if item.get("type") != "message":
                    continue
                contents = item.get("content", [])
                if not isinstance(contents, list):
                    continue
                for chunk in contents:
                    if not isinstance(chunk, dict):
                        continue
                    if chunk.get("type") in {"output_text", "text"} and isinstance(chunk.get("text"), str):
                        parts.append(chunk["text"])
        return "\n".join(parts).strip()

    def _parse_usage(
        self,
        body: dict[str, Any],
        latency_ms: float,
        operation: str,
        repository: str,
    ) -> TokenUsage:
        usage_obj = body.get("usage")
        usage_raw: dict[str, Any] = usage_obj if isinstance(usage_obj, dict) else {}
        input_tokens = int(usage_raw.get("input_tokens", 0) or 0)
        output_tokens = int(usage_raw.get("output_tokens", 0) or 0)
        total_tokens = int(usage_raw.get("total_tokens", input_tokens + output_tokens) or 0)

        input_details = usage_raw.get("input_tokens_details")
        cached_tokens = 0
        if isinstance(input_details, dict):
            cached_tokens = int(input_details.get("cached_tokens", 0) or 0)

        output_details = usage_raw.get("output_tokens_details")
        reasoning_tokens = 0
        if isinstance(output_details, dict):
            reasoning_tokens = int(output_details.get("reasoning_tokens", 0) or 0)

        model_used = str(body.get("model") or self._config.model)
        estimated_cost = self._pricing.estimate_cost_usd(
            model=model_used,
            input_tokens=input_tokens,
            cached_input_tokens=cached_tokens,
            output_tokens=output_tokens,
        )
        api_cost = self._pricing.ticks_to_usd(usage_raw.get("cost_in_usd_ticks"))

        return TokenUsage(
            model=model_used,
            input_tokens=input_tokens,
            cached_input_tokens=cached_tokens,
            output_tokens=output_tokens,
            reasoning_tokens=reasoning_tokens,
            total_tokens=total_tokens,
            estimated_cost_usd=estimated_cost,
            api_reported_cost_usd=api_cost,
            latency_ms=round(latency_ms, 2),
            operation=operation,
            repository=repository,
        )

    def _compute_retry_delay(self, attempt: int, retry_after: str | None) -> float:
        if retry_after:
            try:
                parsed = float(retry_after)
                if parsed > 0:
                    return min(parsed, 60.0)
            except ValueError:
                pass
        base = self._config.retry_backoff_base_seconds * (2**attempt)
        jitter = random.uniform(0.0, 0.5)  # noqa: S311
        return float(min(base + jitter, 60.0))

    def create_response(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        operation: str,
        repository: str = "",
        schema_name: str | None = None,
        json_schema: dict[str, Any] | None = None,
        prompt_cache_key: str | None = None,
    ) -> GrokResponse:
        """Invoke `POST /v1/responses` with retries, caching headers, and usage tracking."""
        payload = self._build_payload(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            schema_name=schema_name,
            json_schema=json_schema,
            prompt_cache_key=prompt_cache_key,
        )
        headers: dict[str, str] = {}
        if self._config.enable_prompt_caching and prompt_cache_key:
            headers["x-grok-conv-id"] = prompt_cache_key

        last_error: Exception | None = None
        for attempt in range(self._config.max_retries + 1):
            started = time.perf_counter()
            try:
                resp = self._http.post("/responses", json=payload, headers=headers)
            except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError) as exc:
                last_error = exc
                if attempt < self._config.max_retries:
                    self._sleep(self._compute_retry_delay(attempt, None))
                    continue
                raise GrokAPIError(f"xAI API network/timeout error after retries: {exc}") from exc

            latency_ms = (time.perf_counter() - started) * 1000.0

            if resp.status_code in {401, 403}:
                raise GrokAuthError(
                    f"xAI API authentication failed (HTTP {resp.status_code}). "
                    "Verify XAI_API_KEY secret and account permissions.",
                    status_code=resp.status_code,
                )

            if resp.status_code in RETRYABLE_STATUS_CODES:
                if attempt < self._config.max_retries:
                    delay = self._compute_retry_delay(attempt, resp.headers.get("Retry-After"))
                    self._sleep(delay)
                    continue
                if resp.status_code == 429:
                    raise GrokRateLimitError(
                        "xAI API rate limit exceeded after maximum retries (HTTP 429).",
                        status_code=429,
                    )
                raise GrokAPIError(
                    f"xAI API server error after retries (HTTP {resp.status_code}).",
                    status_code=resp.status_code,
                )

            if resp.status_code >= 400:
                # Never echo headers/keys; extract only safe error message from JSON body.
                detail = ""
                try:
                    err_json = resp.json()
                    if isinstance(err_json, dict):
                        err_obj = err_json.get("error")
                        if isinstance(err_obj, dict):
                            detail = str(err_obj.get("message", ""))
                        elif isinstance(err_obj, str):
                            detail = err_obj
                except ValueError:
                    detail = resp.text[:300]
                raise GrokAPIError(
                    f"xAI API request rejected (HTTP {resp.status_code}): {detail}",
                    status_code=resp.status_code,
                )

            try:
                body = resp.json()
            except ValueError as exc:
                raise GrokAPIError(f"xAI API returned invalid JSON: {exc}") from exc

            if not isinstance(body, dict):
                raise GrokAPIError("xAI API returned unexpected non-object response.")

            output_text = self._extract_output_text(body)
            usage = self._parse_usage(
                body=body,
                latency_ms=latency_ms,
                operation=operation,
                repository=repository,
            )
            return GrokResponse(
                response_id=str(body.get("id", "")),
                model=usage.model,
                text=output_text,
                usage=usage,
                status=str(body.get("status", "unknown")),
            )

        raise GrokAPIError(f"xAI API request failed: {last_error}")

    def create_structured(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        schema_name: str,
        json_schema: dict[str, Any],
        response_model: type[T],
        operation: str,
        repository: str = "",
        prompt_cache_key: str | None = None,
    ) -> tuple[T, GrokResponse]:
        """Request strict structured JSON output and validate it with Pydantic."""
        grok_resp = self.create_response(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            operation=operation,
            repository=repository,
            schema_name=schema_name,
            json_schema=json_schema,
            prompt_cache_key=prompt_cache_key,
        )
        raw_text = grok_resp.text.strip()
        if not raw_text:
            raise GrokSchemaError(
                f"xAI API returned empty structured output for '{schema_name}' (status={grok_resp.status})."
            )
        try:
            parsed_json = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            raise GrokSchemaError(
                f"xAI API structured output for '{schema_name}' was not valid JSON: {exc}"
            ) from exc

        try:
            validated = response_model.model_validate(parsed_json)
        except ValidationError as exc:
            raise GrokSchemaError(
                f"xAI API structured output for '{schema_name}' failed validation: {exc}"
            ) from exc

        return validated, grok_resp

    def check_connectivity(self) -> tuple[bool, str]:
        """Verify XAI_API_KEY against `GET /v1/models` without consuming inference tokens."""
        try:
            resp = self._http.get("/models")
        except httpx.HTTPError as exc:
            return False, f"Network error reaching xAI API: {exc}"
        if resp.status_code == 200:
            return True, "xAI API key validated successfully against /v1/models."
        if resp.status_code in {401, 403}:
            return False, f"xAI API key rejected (HTTP {resp.status_code})."
        return False, f"Unexpected status from xAI API /v1/models: HTTP {resp.status_code}"
