"""Shared fixtures for mocked GitHub App, xAI Grok API, and engine tests."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from github_context_manager.config import AppConfig


@pytest.fixture(scope="session")
def test_rsa_keypair() -> tuple[str, str]:
    """Generate an ephemeral 2048-bit RSA keypair for unit-testing GitHub App JWT signing."""
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")
    public_pem = (
        private_key.public_key()
        .public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        .decode("utf-8")
    )
    return private_pem, public_pem


@pytest.fixture
def sample_config(tmp_path: Path) -> AppConfig:
    """Return an AppConfig pointing audit logs to a temporary directory."""
    cfg = AppConfig()
    cfg.observability.audit_log_dir = str(tmp_path / "audit-reports")
    return cfg


def make_grok_response_payload(
    structured_obj: dict[str, Any],
    *,
    model: str = "grok-4.7",
    input_tokens: int = 1200,
    cached_tokens: int = 800,
    output_tokens: int = 300,
    reasoning_tokens: int = 50,
    cost_in_usd_ticks: int | None = None,
) -> dict[str, Any]:
    """Build a realistic xAI `/v1/responses` JSON payload."""
    usage: dict[str, Any] = {
        "input_tokens": input_tokens,
        "input_tokens_details": {"cached_tokens": cached_tokens},
        "output_tokens": output_tokens,
        "output_tokens_details": {"reasoning_tokens": reasoning_tokens},
        "total_tokens": input_tokens + output_tokens,
    }
    if cost_in_usd_ticks is not None:
        usage["cost_in_usd_ticks"] = cost_in_usd_ticks

    text = json.dumps(structured_obj)
    return {
        "id": "resp_test_123456",
        "object": "response",
        "status": "completed",
        "model": model,
        "output": [
            {
                "id": "msg_test_1",
                "type": "message",
                "role": "assistant",
                "content": [{"type": "output_text", "text": text}],
            }
        ],
        "usage": usage,
    }
