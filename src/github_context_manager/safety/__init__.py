"""Mandatory safety protections for GitHub Context Manager."""

from __future__ import annotations

from github_context_manager.safety.injection import (
    detect_prompt_injection,
    wrap_untrusted_content,
)
from github_context_manager.safety.policy import (
    PathPolicy,
    is_protected_source_or_workflow_path,
    is_sensitive_file_path,
    normalize_repo_path,
)
from github_context_manager.safety.secrets import (
    SecretFinding,
    redact_secrets,
    scan_for_secrets,
)
from github_context_manager.safety.validator import (
    SafetyViolationError,
    validate_commit_verification,
    validate_planned_changes,
)

__all__ = [
    "PathPolicy",
    "SafetyViolationError",
    "SecretFinding",
    "detect_prompt_injection",
    "is_protected_source_or_workflow_path",
    "is_sensitive_file_path",
    "normalize_repo_path",
    "redact_secrets",
    "scan_for_secrets",
    "validate_commit_verification",
    "validate_planned_changes",
    "wrap_untrusted_content",
]
