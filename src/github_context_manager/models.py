"""Core domain models for GitHub Context Manager."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


class ExecutionMode(StrEnum):
    """Execution mode for the context engine."""

    AUDIT = "audit"
    SYNCHRONIZE = "synchronize"


class DiscoveryMode(StrEnum):
    """How target repositories are discovered."""

    EXPLICIT = "explicit"
    INSTALLATION = "installation"
    HYBRID = "hybrid"


class RepositoryPolicy(BaseModel):
    """Per-repository execution policy override."""

    mode: ExecutionMode = ExecutionMode.AUDIT
    sync_enabled: bool = False
    branch: str | None = None
    notes: str = ""
    allowed_paths: list[str] | None = None


class RepositoryInfo(BaseModel):
    """Metadata describing an authorized GitHub repository."""

    owner: str
    name: str
    full_name: str
    default_branch: str = "main"
    private: bool = False
    archived: bool = False
    disabled: bool = False
    fork: bool = False
    size_kb: int = 0
    description: str | None = None
    language: str | None = None
    topics: list[str] = Field(default_factory=list)
    html_url: str = ""
    installation_id: int | None = None
    policy: RepositoryPolicy = Field(default_factory=RepositoryPolicy)


class CollectedFile(BaseModel):
    """A single safely collected repository file excerpt."""

    path: str
    content: str
    size_bytes: int
    truncated: bool = False
    redactions_applied: int = 0
    injection_signals: list[str] = Field(default_factory=list)


class RepoSnapshot(BaseModel):
    """Read-only snapshot of a repository prepared for classification and memory generation."""

    repo: RepositoryInfo
    head_sha: str
    default_branch: str
    tree_paths: list[str] = Field(default_factory=list)
    collected_files: list[CollectedFile] = Field(default_factory=list)
    existing_context_files: dict[str, str] = Field(default_factory=dict)
    excluded_sensitive_paths: list[str] = Field(default_factory=list)
    injection_warnings: list[str] = Field(default_factory=list)
    source_fingerprint: str = ""
    collected_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class ProjectClassification(BaseModel):
    """Structured classification of a repository."""

    project_type: str
    primary_language: str
    languages: list[str] = Field(default_factory=list)
    frameworks: list[str] = Field(default_factory=list)
    architecture_style: str
    maturity: str
    confidence: float = Field(ge=0.0, le=1.0)
    key_entrypoints: list[str] = Field(default_factory=list)
    risk_flags: list[str] = Field(default_factory=list)
    summary: str


class KeyModule(BaseModel):
    """A key directory or file and its responsibility."""

    path: str
    responsibility: str


class RepositoryMemory(BaseModel):
    """Structured independent repository-level memory."""

    overview: str
    architecture_summary: str
    key_modules: list[KeyModule] = Field(default_factory=list)
    conventions: list[str] = Field(default_factory=list)
    dependencies_and_integrations: list[str] = Field(default_factory=list)
    operational_notes: list[str] = Field(default_factory=list)
    open_questions_and_gaps: list[str] = Field(default_factory=list)
    change_summary: str = "Initial repository memory baseline."


class MasterPromptSpec(BaseModel):
    """Structured specification used to render `.context/MASTER_PROMPT.md`."""

    role_definition: str
    repository_purpose: str
    tech_stack_and_constraints: list[str] = Field(default_factory=list)
    coding_standards: list[str] = Field(default_factory=list)
    testing_and_validation: list[str] = Field(default_factory=list)
    protected_boundaries: list[str] = Field(default_factory=list)
    workflow_instructions: list[str] = Field(default_factory=list)
    non_goals_and_guardrails: list[str] = Field(default_factory=list)


class TokenUsage(BaseModel):
    """Token accounting for a single Grok API invocation."""

    model: str
    input_tokens: int = 0
    cached_input_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0
    total_tokens: int = 0
    estimated_cost_usd: float = 0.0
    api_reported_cost_usd: float | None = None
    latency_ms: float = 0.0
    operation: str = ""
    repository: str = ""


class PlannedFileChange(BaseModel):
    """A proposed create/update operation on an allowlisted context file."""

    path: str
    new_content: str
    previous_content: str | None = None
    action: str = "update"  # create | update | unchanged
    diff_bytes: int = 0
    sha256: str = ""


class CommitVerificationResult(BaseModel):
    """Verification metadata for a direct commit made to an authorized default branch."""

    verified: bool
    commit_sha: str
    expected_parent_sha: str
    actual_parent_shas: list[str] = Field(default_factory=list)
    committed_files: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)


class RepoRunStatus(StrEnum):
    """Outcome status for processing a single repository."""

    AUDITED = "audited"
    SYNCHRONIZED = "synchronized"
    UNCHANGED = "unchanged"
    DRY_RUN = "dry_run"
    SKIPPED = "skipped"
    BLOCKED_SAFETY = "blocked_safety"
    BLOCKED_BRANCH_PROTECTION = "blocked_branch_protection"
    FAILED = "failed"


class RepositoryRunResult(BaseModel):
    """Complete result for a single repository processed during a run."""

    repository: str
    default_branch: str
    head_sha: str = ""
    mode: ExecutionMode
    status: RepoRunStatus
    classification: ProjectClassification | None = None
    planned_changes: list[PlannedFileChange] = Field(default_factory=list)
    commit_sha: str | None = None
    commit_verification: CommitVerificationResult | None = None
    token_usage: list[TokenUsage] = Field(default_factory=list)
    total_cost_usd: float = 0.0
    safety_findings: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    error: str | None = None
    duration_seconds: float = 0.0


class RunSummary(BaseModel):
    """Aggregate report for an entire Context Manager run."""

    run_id: str
    started_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    completed_at: datetime | None = None
    mode: ExecutionMode
    dry_run: bool = False
    model: str
    repositories_discovered: int = 0
    repositories_processed: int = 0
    repositories_synchronized: int = 0
    repositories_unchanged: int = 0
    repositories_blocked: int = 0
    repositories_failed: int = 0
    total_input_tokens: int = 0
    total_cached_tokens: int = 0
    total_output_tokens: int = 0
    total_cost_usd: float = 0.0
    results: list[RepositoryRunResult] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
