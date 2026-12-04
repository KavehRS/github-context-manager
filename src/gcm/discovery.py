"""Repository discovery across every installation of the GitHub App."""

from __future__ import annotations

import fnmatch
from dataclasses import dataclass, field

from gcm.audit import AuditLogger
from gcm.config import DiscoveryConfig
from gcm.github.app_auth import GitHubAppAuth


@dataclass
class Repository:
    owner: str
    name: str
    installation_id: int
    default_branch: str = "main"
    private: bool = False
    fork: bool = False
    archived: bool = False
    disabled: bool = False
    size: int = 0
    description: str | None = None
    html_url: str = ""
    pushed_at: str | None = None
    topics: list[str] = field(default_factory=list)
    language: str | None = None
    license: str | None = None

    @property
    def full_name(self) -> str:
        return f"{self.owner}/{self.name}"

    @classmethod
    def from_api(cls, data: dict, installation_id: int) -> Repository:
        return cls(
            owner=data["owner"]["login"],
            name=data["name"],
            installation_id=installation_id,
            default_branch=data.get("default_branch") or "main",
            private=bool(data.get("private")),
            fork=bool(data.get("fork")),
            archived=bool(data.get("archived")),
            disabled=bool(data.get("disabled")),
            size=int(data.get("size") or 0),
            description=data.get("description"),
            html_url=data.get("html_url", ""),
            pushed_at=data.get("pushed_at"),
            topics=list(data.get("topics") or []),
            language=data.get("language"),
            license=(data.get("license") or {}).get("spdx_id"),
        )


@dataclass
class DiscoveryResult:
    selected: list[Repository]
    skipped: list[tuple[str, str]]


def _matches(name: str, patterns: list[str]) -> bool:
    return any(fnmatch.fnmatchcase(name.lower(), p.lower()) for p in patterns)


def filter_reason(repo: Repository, config: DiscoveryConfig, only: list[str] | None) -> str | None:
    if only and repo.full_name.lower() not in {o.lower() for o in only}:
        return "not_requested"
    if repo.disabled:
        return "disabled"
    if repo.archived and not config.include_archived:
        return "archived"
    if repo.fork and not config.include_forks:
        return "fork"
    if repo.private and not config.include_private:
        return "private"
    if not _matches(repo.full_name, config.include):
        return "not_included"
    if _matches(repo.full_name, config.exclude):
        return "excluded"
    if repo.size == 0:
        return "empty"
    return None


class RepositoryDiscovery:
    def __init__(self, auth: GitHubAppAuth, config: DiscoveryConfig, installation_ids: list[int],
                 audit: AuditLogger):
        self.auth = auth
        self.config = config
        self.installation_ids = set(installation_ids)
        self.audit = audit

    def discover(self, only: list[str] | None = None) -> DiscoveryResult:
        candidates: dict[str, Repository] = {}
        for installation in self.auth.list_installations():
            installation_id = int(installation["id"])
            account = (installation.get("account") or {}).get("login", "?")
            if self.installation_ids and installation_id not in self.installation_ids:
                self.audit.event("installation_skipped", installation_id=installation_id, account=account,
                                 reason="not in github.installation_ids")
                continue
            if installation.get("suspended_at"):
                self.audit.event("installation_skipped", installation_id=installation_id, account=account,
                                 reason="suspended", level="warning")
                continue
            client = self.auth.installation_client(installation_id)
            count = 0
            for data in client.paginate("/installation/repositories", item_key="repositories"):
                repo = Repository.from_api(data, installation_id)
                candidates.setdefault(repo.full_name.lower(), repo)
                count += 1
            self.audit.event("installation_discovered", installation_id=installation_id, account=account,
                             repositories=count)

        selected: list[Repository] = []
        skipped: list[tuple[str, str]] = []
        for repo in sorted(candidates.values(), key=lambda r: r.pushed_at or "", reverse=True):
            reason = filter_reason(repo, self.config, only)
            if reason:
                skipped.append((repo.full_name, reason))
            else:
                selected.append(repo)

        limit = self.config.max_repositories_per_run
        for repo in selected[limit:]:
            skipped.append((repo.full_name, "run_limit"))
        selected = selected[:limit]

        if only:
            found = {r.lower() for r in candidates}
            for requested in only:
                if requested.lower() not in found:
                    skipped.append((requested, "not_accessible_to_app"))
        return DiscoveryResult(selected, skipped)
