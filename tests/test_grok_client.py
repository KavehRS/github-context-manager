"""Mocked tests for the xAI Grok Responses API client."""

from __future__ import annotations

import json

import httpx
import pytest

from github_context_manager.config import GrokConfig
from github_context_manager.grok.client import (
    GrokAuthError,
    GrokClient,
    GrokRateLimitError,
    GrokSchemaError,
)
from github_context_manager.grok.schemas import PROJECT_CLASSIFICATION_SCHEMA
from github_context_manager.models import ProjectClassification
from tests.conftest import make_grok_response_payload


def test_grok_client_requires_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("XAI_API_KEY", raising=False)
    with pytest.raises(GrokAuthError):
        GrokClient(GrokConfig())


def test_grok_structured_output_and_prompt_caching_headers() -> None:
    captured_requests: list[httpx.Request] = []

    classification_obj = {
        "project_type": "automation",
        "primary_language": "Python",
        "languages": ["Python"],
        "frameworks": ["Pydantic", "httpx"],
        "architecture_style": "modular-python-package",
        "maturity": "active",
        "confidence": 0.92,
        "key_entrypoints": ["src/github_context_manager/cli.py"],
        "risk_flags": [],
        "summary": "Automated context manager for GitHub repositories.",
    }

    def handler(request: httpx.Request) -> httpx.Response:
        captured_requests.append(request)
        return httpx.Response(
            200,
            json=make_grok_response_payload(
                classification_obj,
                input_tokens=2000,
                cached_tokens=1500,
                output_tokens=250,
            ),
        )

    http = httpx.Client(
        base_url="https://api.x.ai/v1",
        transport=httpx.MockTransport(handler),
        headers={"Authorization": "Bearer test-key"},
    )
    client = GrokClient(GrokConfig(), api_key="test-key", http_client=http, sleep_fn=lambda _: None)

    result, resp = client.create_structured(
        system_prompt="System prompt",
        user_prompt="Analyze repo",
        schema_name="project_classification",
        json_schema=PROJECT_CLASSIFICATION_SCHEMA,
        response_model=ProjectClassification,
        operation="classify_project",
        repository="KavehRS/github-context-manager",
        prompt_cache_key="gcm-classify-abc123",
    )

    assert result.project_type == "automation"
    assert result.primary_language == "Python"
    assert resp.usage.cached_input_tokens == 1500
    assert resp.usage.estimated_cost_usd > 0

    req = captured_requests[0]
    assert req.url.path == "/v1/responses"
    assert req.headers["x-grok-conv-id"] == "gcm-classify-abc123"
    body = json.loads(req.content.decode("utf-8"))
    assert body["model"] == "grok-4.7"
    assert body["store"] is False
    assert body["prompt_cache_key"] == "gcm-classify-abc123"
    assert body["text"]["format"]["type"] == "json_schema"
    assert body["text"]["format"]["strict"] is True


def test_grok_retries_on_429_then_succeeds() -> None:
    attempts = {"count": 0}
    sleeps: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts["count"] += 1
        if attempts["count"] < 3:
            return httpx.Response(429, headers={"Retry-After": "1"}, json={"error": "rate_limited"})
        return httpx.Response(
            200,
            json={"id": "r1", "status": "completed", "model": "grok-4.7", "output_text": "ok", "usage": {}},
        )

    http = httpx.Client(base_url="https://api.x.ai/v1", transport=httpx.MockTransport(handler))
    cfg = GrokConfig(max_retries=3)
    client = GrokClient(cfg, api_key="test-key", http_client=http, sleep_fn=sleeps.append)

    resp = client.create_response(system_prompt="sys", user_prompt="hi", operation="test")
    assert resp.text == "ok"
    assert attempts["count"] == 3
    assert sleeps == [1.0, 1.0]


def test_grok_raises_rate_limit_after_exhausting_retries() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, json={"error": "rate_limited"})

    http = httpx.Client(base_url="https://api.x.ai/v1", transport=httpx.MockTransport(handler))
    client = GrokClient(
        GrokConfig(max_retries=1),
        api_key="test-key",
        http_client=http,
        sleep_fn=lambda _: None,
    )
    with pytest.raises(GrokRateLimitError):
        client.create_response(system_prompt="sys", user_prompt="hi", operation="test")


def test_grok_raises_auth_error_on_401() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": "invalid api key"})

    http = httpx.Client(base_url="https://api.x.ai/v1", transport=httpx.MockTransport(handler))
    client = GrokClient(GrokConfig(), api_key="bad-key", http_client=http)
    with pytest.raises(GrokAuthError):
        client.create_response(system_prompt="sys", user_prompt="hi", operation="test")


def test_grok_raises_schema_error_on_malformed_json() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"id": "r1", "status": "completed", "output_text": "not-json", "usage": {}},
        )

    http = httpx.Client(base_url="https://api.x.ai/v1", transport=httpx.MockTransport(handler))
    client = GrokClient(GrokConfig(), api_key="test-key", http_client=http)
    with pytest.raises(GrokSchemaError):
        client.create_structured(
            system_prompt="sys",
            user_prompt="hi",
            schema_name="project_classification",
            json_schema=PROJECT_CLASSIFICATION_SCHEMA,
            response_model=ProjectClassification,
            operation="classify",
        )
