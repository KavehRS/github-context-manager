"""End-to-end Context Engine orchestrating discovery, analysis, safety validation, and direct commits."""

from __future__ import annotations

import json
import time
import uuid
from datetime import UTC, datetime

from github_context_manager.config import AppConfig
from github_context_manager.engine.classifier import ProjectClassifier
from github_context_manager.engine.collector import RepositoryCollector
from github_context_manager.engine.master_prompt import (
    MasterPromptSynchronizer,
    render_master_prompt_markdown,
)
from github_context_manager.engine.memory import (
    MemoryGenerator,
    render_context_json,
    render_memory_markdown,
)
from github_context_manager.github.client import BranchProtectionError, GitHubClient
from github_context_manager.github.discovery import RepositoryDiscovery
from github_context_manager.grok.client import BudgetExceededError, GrokClient
from github_context_manager.models import (
    ExecutionMode,
    PlannedFileChange,
    RepoRunStatus,
    RepositoryInfo,
    RepositoryRunResult,
    RunSummary,
    TokenUsage,
)
from github_context_manager.observability.audit_log import AuditLogger
from github_context_manager.observability.tracker import CostAndTokenTracker
from github_context_manager.prompts.loader import PromptLoader
from github_context_manager.safety.validator import (
    build_planned_change,
    validate_commit_verification,
    validate_planned_changes,
)


class ContextEngine:
    """Coordinates read-only audits and safe direct-commit context synchronization."""

    def __init__(
        self,
        *,
        config: AppConfig,
        github_client: GitHubClient,
        grok_client: GrokClient,
        prompt_loader: PromptLoader | None = None,
        run_id: str | None = None,
    ) -> None:
        self._config = config
        self._github = github_client
        self._grok = grok_client
        self._prompts = prompt_loader or PromptLoader()
        self._run_id = run_id or datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ-") + uuid.uuid4().hex[:8]
        self._discovery = RepositoryDiscovery(config, github_client)
        self._collector = RepositoryCollector(github_client, config.safety)
        self._classifier = ProjectClassifier(grok_client, self._prompts)
        self._memory = MemoryGenerator(grok_client, self._prompts)
        self._master_prompt = MasterPromptSynchronizer(grok_client, self._prompts)
        self._tracker = CostAndTokenTracker(config.execution.max_cost_usd_per_run)
        self._audit = AuditLogger(
            config.observability.audit_log_dir,
            self._run_id,
            redact_secrets_enabled=config.observability.redact_secrets_in_logs,
        )

    @property
    def run_id(self) -> str:
        return self._run_id

    @property
    def audit_logger(self) -> AuditLogger:
        return self._audit

    @staticmethod
    def _extract_existing_fingerprint(existing_context_json: str | None) -> str | None:
        if not existing_context_json:
            return None
        try:
            data = json.loads(existing_context_json)
            if isinstance(data, dict):
                fp = data.get("source_fingerprint")
                if isinstance(fp, str):
                    return fp
        except json.JSONDecodeError:
            return None
        return None

    def _build_commit_message(self, repo: RepositoryInfo, active_changes: list[PlannedFileChange]) -> str:
        changed_list = ", ".join(c.path for c in active_changes)
        return (
            f"{self._config.execution.commit_message_prefix}\n\n"
            f"Updated files: {changed_list}\n"
            f"Repository: {repo.full_name}\n"
            f"Context-Manager-Run-Id: {self._run_id}\n"
        )

    def _process_repository(
        self,
        repo: RepositoryInfo,
        *,
        mode: ExecutionMode,
        dry_run: bool,
        allow_writes: bool,
    ) -> RepositoryRunResult:
        started = time.perf_counter()
        usage_records: list[TokenUsage] = []
        warnings: list[str] = []
        safety_findings: list[str] = []

        self._audit.record(
            "repository_started",
            repository=repo.full_name,
            details={"mode": mode.value, "dry_run": dry_run, "default_branch": repo.default_branch},
        )

        # Effective per-repo write eligibility check
        repo_writes_permitted = (
            mode == ExecutionMode.SYNCHRONIZE
            and not dry_run
            and allow_writes
            and repo.policy.sync_enabled
            and repo.policy.mode == ExecutionMode.SYNCHRONIZE
        )

        try:
            self._tracker.assert_budget_available()
            snapshot = self._collector.collect(repo)
            warnings.extend(snapshot.injection_warnings)
            if snapshot.excluded_sensitive_paths:
                warnings.append(
                    f"Excluded {len(snapshot.excluded_sensitive_paths)} sensitive path(s) from snapshot."
                )

            # Fast idempotency check: if source fingerprint matches existing `.context/context.json`
            # and all allowlisted files already exist, skip LLM calls when skip_unchanged is enabled.
            existing_fp = self._extract_existing_fingerprint(
                snapshot.existing_context_files.get(".context/context.json")
            )
            allowed_paths = repo.policy.allowed_paths or self._config.safety.allowed_paths
            all_exist = all(p in snapshot.existing_context_files for p in allowed_paths)
            if (
                self._config.execution.skip_unchanged
                and existing_fp is not None
                and existing_fp == snapshot.source_fingerprint
                and all_exist
            ):
                self._audit.record(
                    "repository_unchanged_fingerprint",
                    repository=repo.full_name,
                    details={"source_fingerprint": snapshot.source_fingerprint},
                )
                return RepositoryRunResult(
                    repository=repo.full_name,
                    default_branch=snapshot.default_branch,
                    head_sha=snapshot.head_sha,
                    mode=mode,
                    status=RepoRunStatus.UNCHANGED,
                    warnings=warnings,
                    duration_seconds=round(time.perf_counter() - started, 3),
                )

            # Step 1: Project classification
            self._tracker.assert_budget_available()
            classification, cls_usage = self._classifier.classify(snapshot)
            self._tracker.record(cls_usage)
            usage_records.append(cls_usage)

            # In pure audit mode without sync preview, we still validate memory & master prompt
            # generation if mode == SYNCHRONIZE or dry_run, or return audited classification in audit mode.
            if mode == ExecutionMode.AUDIT and not dry_run:
                self._audit.record(
                    "repository_audited",
                    repository=repo.full_name,
                    details={
                        "project_type": classification.project_type,
                        "primary_language": classification.primary_language,
                        "confidence": classification.confidence,
                        "has_existing_context": bool(snapshot.existing_context_files),
                    },
                )
                return RepositoryRunResult(
                    repository=repo.full_name,
                    default_branch=snapshot.default_branch,
                    head_sha=snapshot.head_sha,
                    mode=mode,
                    status=RepoRunStatus.AUDITED,
                    classification=classification,
                    token_usage=usage_records,
                    total_cost_usd=self._tracker.repository_cost(repo.full_name),
                    warnings=warnings,
                    duration_seconds=round(time.perf_counter() - started, 3),
                )

            # Step 2: Independent repository-level memory generation
            self._tracker.assert_budget_available()
            memory, mem_usage = self._memory.generate(snapshot, classification)
            self._tracker.record(mem_usage)
            usage_records.append(mem_usage)

            # Step 3: Master Prompt synchronization
            self._tracker.assert_budget_available()
            mp_spec, mp_usage = self._master_prompt.generate(snapshot, classification, memory)
            self._tracker.record(mp_usage)
            usage_records.append(mp_usage)

            # Step 4: Render deterministic context artifacts
            memory_md = render_memory_markdown(
                repo_full_name=repo.full_name,
                classification=classification,
                memory=memory,
                source_fingerprint=snapshot.source_fingerprint,
            )
            master_prompt_md = render_master_prompt_markdown(
                repo_full_name=repo.full_name,
                spec=mp_spec,
                existing_markdown=snapshot.existing_context_files.get(".context/MASTER_PROMPT.md"),
            )
            context_json = render_context_json(
                snapshot=snapshot,
                classification=classification,
                memory=memory,
                model_name=self._config.grok.model,
            )

            rendered_by_path = {
                ".context/MEMORY.md": memory_md,
                ".context/MASTER_PROMPT.md": master_prompt_md,
                ".context/context.json": context_json,
            }

            planned_changes: list[PlannedFileChange] = []
            for path in allowed_paths:
                if path not in rendered_by_path:
                    continue
                planned_changes.append(
                    build_planned_change(
                        path=path,
                        new_content=rendered_by_path[path],
                        previous_content=snapshot.existing_context_files.get(path),
                    )
                )

            active_changes = [c for c in planned_changes if c.action != "unchanged"]
            if not active_changes:
                return RepositoryRunResult(
                    repository=repo.full_name,
                    default_branch=snapshot.default_branch,
                    head_sha=snapshot.head_sha,
                    mode=mode,
                    status=RepoRunStatus.UNCHANGED,
                    classification=classification,
                    planned_changes=planned_changes,
                    token_usage=usage_records,
                    total_cost_usd=self._tracker.repository_cost(repo.full_name),
                    warnings=warnings,
                    duration_seconds=round(time.perf_counter() - started, 3),
                )

            # Step 5: Mandatory Safety Engine validation BEFORE any write
            violations = validate_planned_changes(
                planned_changes,
                self._config.safety,
                override_allowed_paths=repo.policy.allowed_paths,
            )
            if violations:
                safety_findings.extend(violations)
                self._audit.record(
                    "repository_blocked_safety",
                    level="WARNING",
                    repository=repo.full_name,
                    details={"violations": violations},
                )
                return RepositoryRunResult(
                    repository=repo.full_name,
                    default_branch=snapshot.default_branch,
                    head_sha=snapshot.head_sha,
                    mode=mode,
                    status=RepoRunStatus.BLOCKED_SAFETY,
                    classification=classification,
                    planned_changes=planned_changes,
                    token_usage=usage_records,
                    total_cost_usd=self._tracker.repository_cost(repo.full_name),
                    safety_findings=safety_findings,
                    warnings=warnings,
                    duration_seconds=round(time.perf_counter() - started, 3),
                )

            # Dry-run or policy-restricted repository -> do not write
            if not repo_writes_permitted:
                reason = (
                    "dry_run enabled" if dry_run else "writes disabled globally or by per-repository policy"
                )
                warnings.append(f"Changes validated but not committed ({reason}).")
                self._audit.record(
                    "repository_dry_run_complete",
                    repository=repo.full_name,
                    details={"reason": reason, "planned_files": [c.path for c in active_changes]},
                )
                return RepositoryRunResult(
                    repository=repo.full_name,
                    default_branch=snapshot.default_branch,
                    head_sha=snapshot.head_sha,
                    mode=mode,
                    status=RepoRunStatus.DRY_RUN,
                    classification=classification,
                    planned_changes=planned_changes,
                    token_usage=usage_records,
                    total_cost_usd=self._tracker.repository_cost(repo.full_name),
                    warnings=warnings,
                    duration_seconds=round(time.perf_counter() - started, 3),
                )

            # Step 6: Atomic direct commit to authorized default branch (force=False)
            commit_message = self._build_commit_message(repo, active_changes)
            commit_sha = self._github.commit_files_to_branch(
                owner=repo.owner,
                repo=repo.name,
                branch=snapshot.default_branch,
                base_commit_sha=snapshot.head_sha,
                changes=active_changes,
                commit_message=commit_message,
                author_name=self._config.execution.commit_author_name,
                author_email=self._config.execution.commit_author_email,
                installation_id=repo.installation_id,
            )

            # Step 7: Post-commit verification
            verification = None
            if self._config.github.verify_commits:
                actual_parents, committed_files = self._github.get_commit_details(
                    repo.owner,
                    repo.name,
                    commit_sha,
                    installation_id=repo.installation_id,
                )
                verification = validate_commit_verification(
                    commit_sha=commit_sha,
                    expected_parent_sha=snapshot.head_sha,
                    actual_parent_shas=actual_parents,
                    committed_files=committed_files,
                    expected_files=[c.path for c in active_changes],
                    safety_config=self._config.safety,
                    override_allowed_paths=repo.policy.allowed_paths,
                )
                if not verification.verified:
                    safety_findings.extend(verification.errors)
                    self._audit.record(
                        "commit_verification_failed",
                        level="ERROR",
                        repository=repo.full_name,
                        details={"commit_sha": commit_sha, "errors": verification.errors},
                    )
                    return RepositoryRunResult(
                        repository=repo.full_name,
                        default_branch=snapshot.default_branch,
                        head_sha=snapshot.head_sha,
                        mode=mode,
                        status=RepoRunStatus.FAILED,
                        classification=classification,
                        planned_changes=planned_changes,
                        commit_sha=commit_sha,
                        commit_verification=verification,
                        token_usage=usage_records,
                        total_cost_usd=self._tracker.repository_cost(repo.full_name),
                        safety_findings=safety_findings,
                        warnings=warnings,
                        error="Post-commit verification failed.",
                        duration_seconds=round(time.perf_counter() - started, 3),
                    )

            self._audit.record(
                "repository_synchronized",
                repository=repo.full_name,
                details={
                    "commit_sha": commit_sha,
                    "files": [c.path for c in active_changes],
                    "verified": verification.verified if verification else False,
                },
            )
            return RepositoryRunResult(
                repository=repo.full_name,
                default_branch=snapshot.default_branch,
                head_sha=snapshot.head_sha,
                mode=mode,
                status=RepoRunStatus.SYNCHRONIZED,
                classification=classification,
                planned_changes=planned_changes,
                commit_sha=commit_sha,
                commit_verification=verification,
                token_usage=usage_records,
                total_cost_usd=self._tracker.repository_cost(repo.full_name),
                warnings=warnings,
                duration_seconds=round(time.perf_counter() - started, 3),
            )

        except BranchProtectionError as exc:
            self._audit.record(
                "repository_blocked_branch_protection",
                level="WARNING",
                repository=repo.full_name,
                details={"reason": str(exc)},
            )
            return RepositoryRunResult(
                repository=repo.full_name,
                default_branch=repo.default_branch,
                mode=mode,
                status=RepoRunStatus.BLOCKED_BRANCH_PROTECTION,
                token_usage=usage_records,
                total_cost_usd=self._tracker.repository_cost(repo.full_name),
                warnings=[*warnings, str(exc)],
                duration_seconds=round(time.perf_counter() - started, 3),
            )
        except BudgetExceededError as exc:
            self._audit.record(
                "run_budget_exceeded",
                level="ERROR",
                repository=repo.full_name,
                details={"error": str(exc)},
            )
            raise
        except Exception as exc:  # noqa: BLE001
            self._audit.record(
                "repository_failed",
                level="ERROR",
                repository=repo.full_name,
                details={"error": str(exc)},
            )
            return RepositoryRunResult(
                repository=repo.full_name,
                default_branch=repo.default_branch,
                mode=mode,
                status=RepoRunStatus.FAILED,
                token_usage=usage_records,
                total_cost_usd=self._tracker.repository_cost(repo.full_name),
                warnings=warnings,
                error=str(exc),
                duration_seconds=round(time.perf_counter() - started, 3),
            )

    def run(
        self,
        *,
        mode: ExecutionMode | None = None,
        dry_run: bool = False,
        single_repository: str | None = None,
        allow_writes_override: bool | None = None,
    ) -> RunSummary:
        """Execute discovery and context processing across all eligible repositories."""
        effective_mode = mode or self._config.execution.default_mode
        effective_allow_writes = (
            allow_writes_override
            if allow_writes_override is not None
            else self._config.execution.allow_writes
        )

        self._audit.record(
            "run_started",
            details={
                "mode": effective_mode.value,
                "dry_run": dry_run,
                "allow_writes": effective_allow_writes,
                "single_repository": single_repository,
                "model": self._config.grok.model,
                "discovery_mode": self._config.github.discovery_mode.value,
            },
        )

        discovery = self._discovery.discover(single_repository=single_repository)
        for skipped in discovery.skipped:
            self._audit.record(
                "repository_skipped",
                repository=skipped.full_name,
                details={"reason": skipped.reason},
            )

        summary = RunSummary(
            run_id=self._run_id,
            mode=effective_mode,
            dry_run=dry_run,
            model=self._config.grok.model,
            repositories_discovered=len(discovery.selected) + len(discovery.skipped),
            metadata={
                "discovery_mode": self._config.github.discovery_mode.value,
                "skipped_repositories": [
                    {"repository": s.full_name, "reason": s.reason} for s in discovery.skipped
                ],
            },
        )

        for repo in discovery.selected:
            try:
                res = self._process_repository(
                    repo,
                    mode=effective_mode,
                    dry_run=dry_run,
                    allow_writes=effective_allow_writes,
                )
            except BudgetExceededError as exc:
                summary.metadata["budget_halted"] = str(exc)
                break

            summary.results.append(res)
            summary.repositories_processed += 1
            if res.status == RepoRunStatus.SYNCHRONIZED:
                summary.repositories_synchronized += 1
            elif res.status == RepoRunStatus.UNCHANGED:
                summary.repositories_unchanged += 1
            elif res.status in {
                RepoRunStatus.BLOCKED_SAFETY,
                RepoRunStatus.BLOCKED_BRANCH_PROTECTION,
            }:
                summary.repositories_blocked += 1
            elif res.status == RepoRunStatus.FAILED:
                summary.repositories_failed += 1

        summary.completed_at = datetime.now(UTC)
        summary.total_input_tokens = self._tracker.total_input_tokens
        summary.total_cached_tokens = self._tracker.total_cached_tokens
        summary.total_output_tokens = self._tracker.total_output_tokens
        summary.total_cost_usd = self._tracker.total_cost_usd

        self._audit.write_summary(
            summary,
            write_markdown=self._config.observability.write_markdown_summary,
        )
        self._audit.record(
            "run_completed",
            details={
                "processed": summary.repositories_processed,
                "synchronized": summary.repositories_synchronized,
                "unchanged": summary.repositories_unchanged,
                "blocked": summary.repositories_blocked,
                "failed": summary.repositories_failed,
                "total_cost_usd": summary.total_cost_usd,
            },
        )
        return summary
