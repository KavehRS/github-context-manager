"""Tests for configuration loading, validation, and policy resolution."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from github_context_manager.config import AppConfig, SafetyConfig, load_config
from github_context_manager.models import DiscoveryMode, ExecutionMode


def test_load_default_repository_config() -> None:
    cfg = load_config("config/context-manager.yaml")
    assert cfg.execution.default_mode == ExecutionMode.AUDIT
    assert cfg.execution.allow_writes is False
    assert cfg.grok.model == "grok-4.7"
    assert cfg.grok.base_url == "https://api.x.ai/v1"
    assert cfg.grok.store_responses is False
    assert cfg.github.discovery_mode == DiscoveryMode.EXPLICIT
    assert ".context/MEMORY.md" in cfg.safety.allowed_paths
    assert ".context/MASTER_PROMPT.md" in cfg.safety.allowed_paths
    assert ".context/context.json" in cfg.safety.allowed_paths


def test_env_overrides_applied(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GCM_GROK_MODEL", "grok-4.6")
    monkeypatch.setenv("GCM_DISCOVERY_MODE", "installation")
    monkeypatch.setenv("GCM_MAX_COST_USD", "1.25")
    cfg = load_config("config/context-manager.yaml")
    assert cfg.grok.model == "grok-4.6"
    assert cfg.github.discovery_mode == DiscoveryMode.INSTALLATION
    assert cfg.execution.max_cost_usd_per_run == 1.25


def test_safety_config_rejects_paths_outside_context() -> None:
    with pytest.raises(ValidationError):
        SafetyConfig(allowed_paths=["src/app.py"])
    with pytest.raises(ValidationError):
        SafetyConfig(allowed_paths=[".github/workflows/ci.yml"])
    with pytest.raises(ValidationError):
        SafetyConfig(allowed_paths=[".context/../README.md"])


def test_resolve_policy_case_insensitive() -> None:
    cfg = load_config("config/context-manager.yaml")
    policy = cfg.resolve_policy("kavehrs/github-context-manager")
    assert policy.mode == ExecutionMode.AUDIT
    assert policy.sync_enabled is False


def test_missing_config_raises_file_not_found(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        load_config(tmp_path / "does-not-exist.yaml")


def test_invalid_grok_url_rejected() -> None:
    with pytest.raises(ValidationError):
        AppConfig.model_validate({"grok": {"base_url": "http://api.x.ai/v1"}})
