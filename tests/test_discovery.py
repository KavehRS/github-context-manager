"""Tests for repository discovery modes, exclusions, archived/fork filtering, and policy resolution."""

from __future__ import annotations

from typing import cast

from github_context_manager.config import AppConfig
from github_context_manager.github.client import GitHubClient
from github_context_manager.github.discovery import RepositoryDiscovery
from github_context_manager.models import DiscoveryMode, ExecutionMode, RepositoryInfo, RepositoryPolicy


class _FakeGitHubClient:
    def __init__(self, repos: list[RepositoryInfo]) -> None:
        self._repos = repos

    def list_installation_repositories(self, installation_id: int | None = None) -> list[RepositoryInfo]:
        return list(self._repos)

    def get_repository(self, owner: str, repo: str, installation_id: int | None = None) -> RepositoryInfo:
        target = f"{owner}/{repo}".lower()
        for item in self._repos:
            if item.full_name.lower() == target:
                return item
        raise KeyError(target)


def _repo(
    name: str,
    *,
    archived: bool = False,
    fork: bool = False,
    size_kb: int = 120,
) -> RepositoryInfo:
    owner, short = name.split("/", 1)
    return RepositoryInfo(
        owner=owner,
        name=short,
        full_name=name,
        archived=archived,
        fork=fork,
        size_kb=size_kb,
    )


def test_explicit_discovery_only_returns_configured_repos() -> None:
    cfg = AppConfig()
    cfg.github.discovery_mode = DiscoveryMode.EXPLICIT
    cfg.discovery.include = ["KavehRS/alpha"]

    fake = _FakeGitHubClient([_repo("KavehRS/alpha"), _repo("KavehRS/beta")])
    result = RepositoryDiscovery(cfg, cast(GitHubClient, fake)).discover()
    assert [r.full_name for r in result.selected] == ["KavehRS/alpha"]
    assert result.skipped == []


def test_installation_discovery_filters_archived_forks_empty_and_exclusions() -> None:
    cfg = AppConfig()
    cfg.github.discovery_mode = DiscoveryMode.INSTALLATION
    cfg.discovery.exclude = ["KavehRS/legacy-*"]
    cfg.discovery.repository_policies["KavehRS/active-svc"] = RepositoryPolicy(
        mode=ExecutionMode.SYNCHRONIZE,
        sync_enabled=True,
    )

    fake = _FakeGitHubClient(
        [
            _repo("KavehRS/active-svc"),
            _repo("KavehRS/old-archived", archived=True),
            _repo("KavehRS/some-fork", fork=True),
            _repo("KavehRS/empty-repo", size_kb=0),
            _repo("KavehRS/legacy-monolith"),
        ]
    )
    result = RepositoryDiscovery(cfg, cast(GitHubClient, fake)).discover()

    assert [r.full_name for r in result.selected] == ["KavehRS/active-svc"]
    assert result.selected[0].policy.sync_enabled is True
    reasons = {s.full_name: s.reason for s in result.skipped}
    assert reasons == {
        "KavehRS/old-archived": "archived",
        "KavehRS/some-fork": "fork",
        "KavehRS/empty-repo": "empty_repository",
        "KavehRS/legacy-monolith": "excluded_by_pattern",
    }


def test_max_repositories_per_run_enforced() -> None:
    cfg = AppConfig()
    cfg.github.discovery_mode = DiscoveryMode.INSTALLATION
    cfg.execution.max_repositories_per_run = 2

    fake = _FakeGitHubClient([_repo("KavehRS/r1"), _repo("KavehRS/r2"), _repo("KavehRS/r3")])
    result = RepositoryDiscovery(cfg, cast(GitHubClient, fake)).discover()
    assert len(result.selected) == 2
    assert len(result.skipped) == 1
    assert "exceeded_max_repositories_per_run" in result.skipped[0].reason
