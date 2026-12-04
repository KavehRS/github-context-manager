"""GitHub App authentication, REST API client, and repository discovery."""

from __future__ import annotations

from github_context_manager.github.auth import GitHubAppAuth, GitHubAuthError
from github_context_manager.github.client import (
    BranchProtectionError,
    GitHubAPIError,
    GitHubClient,
)
from github_context_manager.github.discovery import RepositoryDiscovery

__all__ = [
    "BranchProtectionError",
    "GitHubAPIError",
    "GitHubAppAuth",
    "GitHubAuthError",
    "GitHubClient",
    "RepositoryDiscovery",
]
