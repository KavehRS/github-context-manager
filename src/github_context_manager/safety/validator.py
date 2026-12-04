"""Diff validation and post-commit verification guardrails."""

from __future__ import annotations

import hashlib
import json

from github_context_manager.config import SafetyConfig
from github_context_manager.models import CommitVerificationResult, PlannedFileChange
from github_context_manager.safety.injection import detect_suspicious_generated_output
from github_context_manager.safety.policy import PathPolicy
from github_context_manager.safety.secrets import scan_for_secrets

USER_OVERRIDE_START = "<!-- BEGIN USER OVERRIDES -->"
USER_OVERRIDE_END = "<!-- END USER OVERRIDES -->"


class SafetyViolationError(RuntimeError):
    """Raised when a proposed change or commit violates mandatory safety policies."""

    def __init__(self, violations: list[str]) -> None:
        self.violations = violations
        super().__init__("Safety policy violation(s): " + "; ".join(violations))


def compute_sha256(content: str) -> str:
    """Compute SHA-256 hex digest of UTF-8 text."""
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def build_planned_change(path: str, new_content: str, previous_content: str | None) -> PlannedFileChange:
    """Construct a PlannedFileChange with accurate action and diff sizing."""
    if previous_content is None:
        action = "create"
        diff_bytes = len(new_content.encode("utf-8"))
    elif previous_content == new_content:
        action = "unchanged"
        diff_bytes = 0
    else:
        action = "update"
        diff_bytes = abs(len(new_content.encode("utf-8")) - len(previous_content.encode("utf-8"))) + len(
            new_content.encode("utf-8")
        )

    return PlannedFileChange(
        path=path,
        new_content=new_content,
        previous_content=previous_content,
        action=action,
        diff_bytes=diff_bytes,
        sha256=compute_sha256(new_content),
    )


def validate_planned_changes(
    changes: list[PlannedFileChange],
    safety_config: SafetyConfig,
    override_allowed_paths: list[str] | None = None,
) -> list[str]:
    """Validate all planned file changes against mandatory safety rules.

    Returns a list of violation descriptions. Empty list means safe to commit.
    """
    violations: list[str] = []
    allowed = override_allowed_paths if override_allowed_paths is not None else safety_config.allowed_paths

    try:
        policy = PathPolicy(allowed)
    except ValueError as exc:
        return [f"Invalid path allowlist configuration: {exc}"]

    active_changes = [c for c in changes if c.action != "unchanged"]
    if len(active_changes) > safety_config.max_files_per_commit:
        violations.append(
            f"Planned commit touches {len(active_changes)} files, exceeding "
            f"max_files_per_commit={safety_config.max_files_per_commit}"
        )

    seen_paths: set[str] = set()
    total_bytes = 0

    for change in active_changes:
        # 1. Strict path allowlist & source/workflow protection
        try:
            normalized = policy.assert_write_allowed(change.path)
        except ValueError as exc:
            violations.append(str(exc))
            continue

        if normalized in seen_paths:
            violations.append(f"Duplicate target path in commit plan: {normalized}")
            continue
        seen_paths.add(normalized)

        # 2. Content integrity & size checks
        if "\x00" in change.new_content:
            violations.append(f"Binary null byte detected in '{normalized}'")
            continue

        encoded = change.new_content.encode("utf-8")
        if len(encoded) == 0:
            violations.append(f"Refusing to write empty content to '{normalized}'")
        if len(encoded) > safety_config.max_file_bytes:
            violations.append(
                f"File '{normalized}' size ({len(encoded)} bytes) exceeds "
                f"max_file_bytes={safety_config.max_file_bytes}"
            )
        total_bytes += len(encoded)

        # 3. Validate JSON integrity for `.json` context files
        if normalized.endswith(".json"):
            try:
                json.loads(change.new_content)
            except json.JSONDecodeError as exc:
                violations.append(f"Generated JSON in '{normalized}' is invalid: {exc}")

        # 4. Mandatory secret scanning on outbound content
        if safety_config.enforce_secret_scanning:
            secret_hits = scan_for_secrets(change.new_content)
            for hit in secret_hits:
                violations.append(
                    f"Secret detected in '{normalized}' line {hit.line_number} "
                    f"({hit.rule_id}: {hit.description})"
                )

        # 5. Prompt injection output checks
        if safety_config.enforce_prompt_injection_guards:
            suspicious = detect_suspicious_generated_output(change.new_content)
            for signal in suspicious:
                violations.append(f"Suspicious directive '{signal}' detected in generated '{normalized}'")

        # 6. Preserve human-authored user override markers in MASTER_PROMPT.md
        if (
            safety_config.preserve_user_override_blocks
            and change.previous_content
            and USER_OVERRIDE_START in change.previous_content
            and USER_OVERRIDE_END in change.previous_content
            and (USER_OVERRIDE_START not in change.new_content or USER_OVERRIDE_END not in change.new_content)
        ):
            violations.append(f"User override markers were lost while updating '{normalized}'")

    if total_bytes > safety_config.max_total_diff_bytes:
        violations.append(
            f"Total planned write size ({total_bytes} bytes) exceeds "
            f"max_total_diff_bytes={safety_config.max_total_diff_bytes}"
        )

    return violations


def validate_commit_verification(
    commit_sha: str,
    expected_parent_sha: str,
    actual_parent_shas: list[str],
    committed_files: list[str],
    expected_files: list[str],
    safety_config: SafetyConfig,
    override_allowed_paths: list[str] | None = None,
) -> CommitVerificationResult:
    """Verify a commit returned by GitHub matches parent continuity and strict allowlist."""
    errors: list[str] = []
    allowed = override_allowed_paths if override_allowed_paths is not None else safety_config.allowed_paths
    policy = PathPolicy(allowed)

    if expected_parent_sha not in actual_parent_shas:
        errors.append(f"Commit parent mismatch: expected {expected_parent_sha}, got {actual_parent_shas}")

    expected_set = set(expected_files)
    committed_set = set(committed_files)
    if committed_set != expected_set:
        errors.append(
            f"Committed file set mismatch: expected {sorted(expected_set)}, got {sorted(committed_set)}"
        )

    for path in committed_files:
        if not policy.is_write_allowed(path):
            errors.append(f"Committed file violates allowlist: {path}")

    return CommitVerificationResult(
        verified=len(errors) == 0,
        commit_sha=commit_sha,
        expected_parent_sha=expected_parent_sha,
        actual_parent_shas=actual_parent_shas,
        committed_files=sorted(committed_files),
        errors=errors,
    )
