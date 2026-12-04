"""Configuration loader and Pydantic schemas for GitHub Context Manager."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field, field_validator

from github_context_manager.models import DiscoveryMode, ExecutionMode, RepositoryPolicy

DEFAULT_CONFIG_PATH = Path("config/context-manager.yaml")
DEFAULT_ALLOWED_PATHS = [
    ".context/MEMORY.md",
    ".context/MASTER_PROMPT.md",
    ".context/context.json",
]


class ExecutionConfig(BaseModel):
    """Execution guardrails and commit metadata."""

    default_mode: ExecutionMode = ExecutionMode.AUDIT
    allow_writes: bool = False
    max_repositories_per_run: int = Field(default=25, ge=1, le=500)
    max_cost_usd_per_run: float = Field(default=2.50, ge=0.01, le=1000.0)
    skip_unchanged: bool = True
    commit_author_name: str = "github-context-manager[bot]"
    commit_author_email: str = "github-context-manager[bot]@users.noreply.github.com"
    commit_message_prefix: str = "chore(context): synchronize repository context [skip ci]"


class GrokConfig(BaseModel):
    """xAI Grok Responses API configuration."""

    base_url: str = "https://api.x.ai/v1"
    model: str = "grok-4.7"
    reasoning_effort: str | None = "low"
    timeout_seconds: float = Field(default=90.0, gt=0.0, le=600.0)
    connect_timeout_seconds: float = Field(default=15.0, gt=0.0, le=120.0)
    max_retries: int = Field(default=4, ge=0, le=10)
    retry_backoff_base_seconds: float = Field(default=2.0, gt=0.0, le=60.0)
    max_output_tokens: int = Field(default=4096, ge=256, le=65536)
    store_responses: bool = False
    enable_prompt_caching: bool = True
    pricing_file: str = "config/pricing.yaml"

    @field_validator("base_url")
    @classmethod
    def _validate_base_url(cls, value: str) -> str:
        cleaned = value.rstrip("/")
        if not cleaned.startswith("https://"):
            raise ValueError("grok.base_url must use https://")
        return cleaned

    @field_validator("reasoning_effort")
    @classmethod
    def _validate_reasoning_effort(cls, value: str | None) -> str | None:
        if value is not None and value not in {"low", "medium", "high", "xhigh"}:
            raise ValueError("grok.reasoning_effort must be one of low, medium, high, xhigh")
        return value


class GitHubConfig(BaseModel):
    """GitHub REST API and discovery configuration."""

    api_base_url: str = "https://api.github.com"
    api_version: str = "2022-11-28"
    timeout_seconds: float = Field(default=30.0, gt=0.0, le=300.0)
    max_retries: int = Field(default=3, ge=0, le=10)
    discovery_mode: DiscoveryMode = DiscoveryMode.EXPLICIT
    verify_commits: bool = True

    @field_validator("api_base_url")
    @classmethod
    def _validate_api_base_url(cls, value: str) -> str:
        cleaned = value.rstrip("/")
        if not cleaned.startswith("https://"):
            raise ValueError("github.api_base_url must use https://")
        return cleaned


class DiscoveryConfig(BaseModel):
    """Repository selection, filtering, and per-repository policies."""

    include: list[str] = Field(default_factory=list)
    exclude: list[str] = Field(default_factory=list)
    skip_archived: bool = True
    skip_disabled: bool = True
    skip_forks: bool = True
    skip_empty: bool = True
    repository_policies: dict[str, RepositoryPolicy] = Field(default_factory=dict)

    @field_validator("include")
    @classmethod
    def _validate_repo_names(cls, values: list[str]) -> list[str]:
        for item in values:
            if "/" not in item or len(item.split("/")) != 2:
                raise ValueError(f"Repository '{item}' must be in 'owner/repo' format")
        return values


class SafetyConfig(BaseModel):
    """Mandatory safety guardrails and allowlists."""

    allowed_paths: list[str] = Field(default_factory=lambda: list(DEFAULT_ALLOWED_PATHS))
    max_files_per_commit: int = Field(default=3, ge=1, le=20)
    max_file_bytes: int = Field(default=131072, ge=1024, le=1048576)
    max_total_diff_bytes: int = Field(default=262144, ge=1024, le=2097152)
    max_collected_files: int = Field(default=40, ge=1, le=200)
    max_bytes_per_collected_file: int = Field(default=16384, ge=512, le=131072)
    max_total_collected_bytes: int = Field(default=120000, ge=4096, le=1000000)
    enforce_secret_scanning: bool = True
    enforce_prompt_injection_guards: bool = True
    preserve_user_override_blocks: bool = True

    @field_validator("allowed_paths")
    @classmethod
    def _validate_allowed_paths(cls, paths: list[str]) -> list[str]:
        if not paths:
            raise ValueError("safety.allowed_paths cannot be empty")
        for p in paths:
            normalized = p.strip().lstrip("/")
            if not normalized.startswith(".context/") or ".." in normalized.split("/"):
                raise ValueError(f"safety.allowed_paths entry '{p}' must stay strictly inside '.context/'")
        return paths


class ObservabilityConfig(BaseModel):
    """Audit logging and reporting configuration."""

    audit_log_dir: str = "audit-reports"
    write_markdown_summary: bool = True
    redact_secrets_in_logs: bool = True


class AppConfig(BaseModel):
    """Top-level GitHub Context Manager configuration."""

    version: int = 1
    execution: ExecutionConfig = Field(default_factory=ExecutionConfig)
    grok: GrokConfig = Field(default_factory=GrokConfig)
    github: GitHubConfig = Field(default_factory=GitHubConfig)
    discovery: DiscoveryConfig = Field(default_factory=DiscoveryConfig)
    safety: SafetyConfig = Field(default_factory=SafetyConfig)
    observability: ObservabilityConfig = Field(default_factory=ObservabilityConfig)

    def resolve_policy(self, full_name: str) -> RepositoryPolicy:
        """Return per-repository policy if configured, else safe default."""
        if full_name in self.discovery.repository_policies:
            return self.discovery.repository_policies[full_name]
        # Case-insensitive lookup for GitHub repository names
        lowered = full_name.lower()
        for key, policy in self.discovery.repository_policies.items():
            if key.lower() == lowered:
                return policy
        return RepositoryPolicy(
            mode=self.execution.default_mode,
            sync_enabled=(
                self.execution.default_mode == ExecutionMode.SYNCHRONIZE and self.execution.allow_writes
            ),
        )


def load_config(path: Path | str | None = None) -> AppConfig:
    """Load YAML configuration and apply safe environment variable overrides."""
    config_path = Path(path) if path is not None else DEFAULT_CONFIG_PATH
    if not config_path.exists():
        raise FileNotFoundError(f"Configuration file not found: {config_path}")

    raw_data: Any = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    if not isinstance(raw_data, dict):
        raise ValueError(f"Configuration file must contain a YAML mapping: {config_path}")

    config = AppConfig.model_validate(raw_data)

    # Safe environment variable overrides (never credentials in config files).
    env_model = os.environ.get("GCM_GROK_MODEL")
    if env_model:
        config.grok.model = env_model.strip()

    env_base_url = os.environ.get("GCM_GROK_BASE_URL")
    if env_base_url:
        config.grok.base_url = env_base_url.strip().rstrip("/")

    env_discovery = os.environ.get("GCM_DISCOVERY_MODE")
    if env_discovery:
        config.github.discovery_mode = DiscoveryMode(env_discovery.strip().lower())

    env_max_cost = os.environ.get("GCM_MAX_COST_USD")
    if env_max_cost:
        config.execution.max_cost_usd_per_run = float(env_max_cost)

    env_audit_dir = os.environ.get("GCM_AUDIT_LOG_DIR")
    if env_audit_dir:
        config.observability.audit_log_dir = env_audit_dir.strip()

    return config
