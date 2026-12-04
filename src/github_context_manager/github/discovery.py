"""Authorized repository discovery, filtering, and per-repository policy resolution."""

from __future__ import annotations

import fnmatch
from dataclasses import dataclass

from github_context_manager.config import AppConfig
from github_context_manager.github.client import GitHubClient
from github_context_manager.models import DiscoveryMode, RepositoryInfo


@dataclass(frozen=True)
class SkippedRepository:
    """Audit record describing why a discovered repository was filtered out."""

    full_name: str
    reason: str


@dataclass(frozen=True)
class DiscoveryResult:
    """Output of repository discovery including selected and skipped repositories."""

    selected: list[RepositoryInfo]
    skipped: list[SkippedRepository]


class RepositoryDiscovery:
    """Discovers authorized repositories via explicit selection or GitHub App installation."""

    def __init__(self, config: AppConfig, github_client: GitHubClient) -> None:
        self._config = config
        self._github = github_client

    def _is_excluded(self, full_name: str) -> bool:
        lowered = full_name.lower()
        return any(fnmatch.fnmatch(lowered, pattern.lower()) for pattern in self._config.discovery.exclude)

    def _filter_repository(self, repo: RepositoryInfo) -> str | None:
        disc = self._config.discovery
        if self._is_excluded(repo.full_name):
            return "excluded_by_pattern"
        if disc.skip_archived and repo.archived:
            return "archived"
        if disc.skip_disabled and repo.disabled:
            return "disabled"
        if disc.skip_forks and repo.fork:
            return "fork"
        if disc.skip_empty and repo.size_kb == 0:
            return "empty_repository"
        return None

    def discover(self, single_repository: str | None = None) -> DiscoveryResult:
        """Discover and filter target repositories according to configured discovery mode."""
        candidates: list[RepositoryInfo] = []

        if single_repository:
            owner, name = single_repository.split("/", 1)
            candidates.append(self._github.get_repository(owner, name))
        else:
            mode = self._config.github.discovery_mode
            if mode == DiscoveryMode.EXPLICIT:
                for full_name in self._config.discovery.include:
                    owner, name = full_name.split("/", 1)
                    candidates.append(self._github.get_repository(owner, name))
            elif mode == DiscoveryMode.INSTALLATION:
                candidates = self._github.list_installation_repositories()
            elif mode == DiscoveryMode.HYBRID:
                installed = self._github.list_installation_repositories()
                include_lower = {r.lower() for r in self._config.discovery.include}
                if include_lower:
                    candidates = [r for r in installed if r.full_name.lower() in include_lower]
                else:
                    candidates = installed

        selected: list[RepositoryInfo] = []
        skipped: list[SkippedRepository] = []
        seen: set[str] = set()

        for repo in candidates:
            key = repo.full_name.lower()
            if key in seen:
                continue
            seen.add(key)

            skip_reason = self._filter_repository(repo)
            if skip_reason is not None and not single_repository:
                skipped.append(SkippedRepository(full_name=repo.full_name, reason=skip_reason))
                continue

            repo.policy = self._config.resolve_policy(repo.full_name)
            selected.append(repo)

        # Enforce max_repositories_per_run safety ceiling.
        max_repos = self._config.execution.max_repositories_per_run
        if len(selected) > max_repos:
            overflow = selected[max_repos:]
            selected = selected[:max_repos]
            for repo in overflow:
                skipped.append(
                    SkippedRepository(
                        full_name=repo.full_name,
                        reason=f"exceeded_max_repositories_per_run({max_repos})",
                    )
                )

        return DiscoveryResult(selected=selected, skipped=skipped)
