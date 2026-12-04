"""Configuration loading (gcm.yaml) and runtime settings (environment variables)."""

from __future__ import annotations

import dataclasses
import os
import types
import typing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from gcm.errors import ConfigError, CredentialsError


@dataclass
class GitHubConfig:
    api_url: str = "https://api.github.com"
    installation_ids: list[int] = field(default_factory=list)


@dataclass
class DiscoveryConfig:
    include: list[str] = field(default_factory=lambda: ["*"])
    exclude: list[str] = field(default_factory=list)
    include_forks: bool = False
    include_archived: bool = False
    include_private: bool = True
    max_repositories_per_run: int = 50
    opt_out_file: str = ".gcm-ignore"


@dataclass
class GrokConfig:
    api_url: str = "https://api.x.ai/v1"
    model: str = "grok-4.7"
    max_output_tokens: int = 6000
    timeout_seconds: int = 240
    max_retries: int = 3
    temperature: float | None = None


@dataclass
class ModelPricing:
    input: float
    output: float
    cached_input: float | None = None
    long_context_threshold: int | None = None
    long_input: float | None = None
    long_cached_input: float | None = None
    long_output: float | None = None


@dataclass
class BudgetConfig:
    max_tokens_per_run: int = 3_000_000
    max_cost_usd_per_run: float = 3.0
    max_cost_usd_per_repo: float = 0.40


@dataclass
class ContextConfig:
    max_context_tokens: int = 60_000
    max_file_bytes: int = 120_000
    max_file_tokens: int = 12_000
    max_tree_entries: int = 1500
    recent_commits: int = 15


@dataclass
class MemoryConfig:
    directory: str = ".context"
    memory_file: str = "MEMORY.md"
    state_file: str = "context.json"
    system_prompt: str = "prompts/memory_system.md"
    request_template: str = "prompts/memory_request.md"
    render_template: str = "templates/MEMORY.md.j2"

    @property
    def memory_path(self) -> str:
        return f"{self.directory}/{self.memory_file}"

    @property
    def state_path(self) -> str:
        return f"{self.directory}/{self.state_file}"


@dataclass
class MasterPromptConfig:
    enabled: bool = True
    template: str = "prompts/master_prompt.md"
    target: str = ".context/MASTER_PROMPT.md"
    agents_md_block: bool = False
    agents_md_path: str = "AGENTS.md"


@dataclass
class PortfolioConfig:
    enabled: bool = True
    repository: str = ""
    directory: str = "portfolio"
    # Private repositories are listed in the portfolio only when the portfolio repository is private,
    # unless this is explicitly enabled.
    include_private_in_public_portfolio: bool = False


@dataclass
class CommitConfig:
    message_prefix: str = "chore(context):"


@dataclass
class SafetyConfig:
    max_files_per_commit: int = 6
    max_generated_bytes: int = 300_000
    extra_sensitive_patterns: list[str] = field(default_factory=list)
    extra_forbidden_write_patterns: list[str] = field(default_factory=list)


@dataclass
class AuditConfig:
    directory: str = "audit-logs"


DEFAULT_PRICING: dict[str, ModelPricing] = {
    "grok-4.7": ModelPricing(
        input=2.0, cached_input=0.5, output=6.0,
        long_context_threshold=200_000, long_input=4.0, long_cached_input=1.0, long_output=12.0,
    ),
}


@dataclass
class Config:
    version: int = 1
    enabled: bool = True
    github: GitHubConfig = field(default_factory=GitHubConfig)
    discovery: DiscoveryConfig = field(default_factory=DiscoveryConfig)
    grok: GrokConfig = field(default_factory=GrokConfig)
    pricing: dict[str, ModelPricing] = field(default_factory=lambda: dict(DEFAULT_PRICING))
    budget: BudgetConfig = field(default_factory=BudgetConfig)
    context: ContextConfig = field(default_factory=ContextConfig)
    memory: MemoryConfig = field(default_factory=MemoryConfig)
    master_prompt: MasterPromptConfig = field(default_factory=MasterPromptConfig)
    portfolio: PortfolioConfig = field(default_factory=PortfolioConfig)
    commit: CommitConfig = field(default_factory=CommitConfig)
    safety: SafetyConfig = field(default_factory=SafetyConfig)
    audit: AuditConfig = field(default_factory=AuditConfig)

    # Directory that relative template paths are resolved against.
    base_dir: Path = field(default_factory=Path.cwd, repr=False)

    def resolve(self, relative: str) -> Path:
        path = Path(relative)
        return path if path.is_absolute() else self.base_dir / path


def _type_matches(value: Any, annotation: Any) -> bool:
    origin = typing.get_origin(annotation)
    if annotation is Any:
        return True
    if origin in (typing.Union, types.UnionType):
        return any(_type_matches(value, arg) for arg in typing.get_args(annotation))
    if annotation is type(None):
        return value is None
    if origin is list:
        (item_type,) = typing.get_args(annotation)
        return isinstance(value, list) and all(_type_matches(v, item_type) for v in value)
    if annotation is float:
        return isinstance(value, int | float) and not isinstance(value, bool)
    if annotation is int:
        return isinstance(value, int) and not isinstance(value, bool)
    if isinstance(annotation, type):
        return isinstance(value, annotation)
    return True


def _build(cls: type, data: Any, where: str):
    if data is None:
        return cls()
    if not isinstance(data, dict):
        raise ConfigError(f"{where}: expected a mapping, got {type(data).__name__}")
    hints = typing.get_type_hints(cls)
    known = {f.name: f for f in dataclasses.fields(cls) if f.init}
    unknown = set(data) - set(known)
    if unknown:
        raise ConfigError(f"{where}: unknown key(s): {', '.join(sorted(unknown))}")
    kwargs = {}
    for name, value in data.items():
        annotation = hints[name]
        if dataclasses.is_dataclass(annotation):
            kwargs[name] = _build(annotation, value, f"{where}.{name}")
            continue
        if not _type_matches(value, annotation):
            raise ConfigError(f"{where}.{name}: invalid value {value!r}")
        kwargs[name] = value
    try:
        return cls(**kwargs)
    except TypeError as exc:
        raise ConfigError(f"{where}: {exc}") from exc


def config_from_dict(data: dict[str, Any], base_dir: Path | None = None) -> Config:
    data = dict(data or {})
    pricing_raw = data.pop("pricing", None)
    for reserved in ("base_dir",):
        if reserved in data:
            raise ConfigError(f"config: '{reserved}' cannot be set in the config file")
    config = _build(Config, data, "config")
    if pricing_raw is not None:
        if not isinstance(pricing_raw, dict):
            raise ConfigError("config.pricing: expected a mapping of model -> prices")
        config.pricing = {
            str(model): _build(ModelPricing, prices, f"config.pricing.{model}")
            for model, prices in pricing_raw.items()
        }
    if base_dir is not None:
        config.base_dir = base_dir
    validate_config(config)
    return config


def validate_config(config: Config) -> None:
    if config.version != 1:
        raise ConfigError(f"Unsupported config version {config.version}")
    if config.discovery.max_repositories_per_run < 1:
        raise ConfigError("discovery.max_repositories_per_run must be >= 1")
    if config.context.max_context_tokens < 2000:
        raise ConfigError("context.max_context_tokens must be >= 2000")
    if config.budget.max_cost_usd_per_repo > config.budget.max_cost_usd_per_run:
        raise ConfigError("budget.max_cost_usd_per_repo cannot exceed budget.max_cost_usd_per_run")
    for name in ("directory", "memory_file", "state_file"):
        value = getattr(config.memory, name)
        if not value or value.startswith("/") or ".." in value.split("/"):
            raise ConfigError(f"memory.{name} must be a relative path without '..'")
    if config.portfolio.enabled and config.portfolio.repository.count("/") != 1:
        raise ConfigError("portfolio.repository must be in 'owner/name' form when portfolio is enabled")


def load_config(path: str | os.PathLike[str] | None = None) -> Config:
    path = Path(path or os.environ.get("GCM_CONFIG", "gcm.yaml"))
    if not path.exists():
        raise ConfigError(f"Config file not found: {path}")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        raise ConfigError(f"Invalid YAML in {path}: {exc}") from exc
    return config_from_dict(data, base_dir=path.resolve().parent)


def _env_bool(name: str, default: bool = False) -> bool:
    value = os.environ.get(name)
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass
class Settings:
    """Secrets and per-run switches sourced from the environment."""

    app_id: str | None = None
    private_key: str | None = field(default=None, repr=False)
    xai_api_key: str | None = field(default=None, repr=False)
    model_override: str | None = None
    dry_run: bool = False
    offline: bool = False
    force: bool = False
    repositories: list[str] = field(default_factory=list)

    @classmethod
    def from_env(cls) -> Settings:
        private_key = os.environ.get("GCM_APP_PRIVATE_KEY") or None
        key_path = os.environ.get("GCM_APP_PRIVATE_KEY_PATH")
        if not private_key and key_path:
            try:
                private_key = Path(key_path).read_text(encoding="utf-8")
            except OSError as exc:
                raise CredentialsError(f"Cannot read GCM_APP_PRIVATE_KEY_PATH: {exc.strerror}") from exc
        if private_key and "\\n" in private_key and "\n" not in private_key.strip():
            private_key = private_key.replace("\\n", "\n")
        repos = os.environ.get("GCM_REPOSITORIES", "")
        return cls(
            app_id=(os.environ.get("GCM_APP_ID") or "").strip() or None,
            private_key=private_key,
            xai_api_key=(os.environ.get("XAI_API_KEY") or "").strip() or None,
            model_override=(os.environ.get("GROK_MODEL") or "").strip() or None,
            dry_run=_env_bool("GCM_DRY_RUN"),
            offline=_env_bool("GCM_OFFLINE"),
            force=_env_bool("GCM_FORCE"),
            repositories=[r.strip() for r in repos.replace(",", " ").split() if r.strip()],
        )

    def require_github(self) -> None:
        missing = [n for n, v in (("GCM_APP_ID", self.app_id), ("GCM_APP_PRIVATE_KEY", self.private_key)) if not v]
        if missing:
            raise CredentialsError(f"Missing GitHub App credentials: {', '.join(missing)}")

    def require_grok(self) -> None:
        if not self.offline and not self.xai_api_key:
            raise CredentialsError("Missing XAI_API_KEY (or run with --offline for heuristic-only memory)")
