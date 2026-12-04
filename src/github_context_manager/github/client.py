"""GitHub REST API client using GitHub App installation tokens with strict safety guarantees."""

from __future__ import annotations

import base64
import time
from typing import Any
from urllib.parse import quote

import httpx

from github_context_manager.config import GitHubConfig
from github_context_manager.github.auth import GitHubAppAuth
from github_context_manager.models import PlannedFileChange, RepositoryInfo

RETRYABLE_GITHUB_STATUSES: frozenset[int] = frozenset({429, 500, 502, 503, 504})


class GitHubAPIError(RuntimeError):
    """Raised on GitHub REST API errors."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        self.status_code = status_code
        super().__init__(message)


class BranchProtectionError(GitHubAPIError):
    """Raised when a commit is rejected by branch protection or non-fast-forward rules."""


class GitHubClient:
    """GitHub REST API client enforcing no-force-push and no-branch-protection-bypass rules."""

    def __init__(
        self,
        config: GitHubConfig,
        auth: GitHubAppAuth,
        http_client: httpx.Client | None = None,
        sleep_fn: Any = None,
    ) -> None:
        self._config = config
        self._auth = auth
        self._owns_client = http_client is None
        self._http = http_client or httpx.Client(
            base_url=config.api_base_url,
            timeout=config.timeout_seconds,
            headers={
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": config.api_version,
                "User-Agent": "github-context-manager/0.1.0",
            },
        )
        self._sleep = sleep_fn or time.sleep

    def close(self) -> None:
        if self._owns_client:
            self._http.close()

    def __enter__(self) -> GitHubClient:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def _request(
        self,
        method: str,
        path: str,
        *,
        installation_id: int | None = None,
        owner: str | None = None,
        repo: str | None = None,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        allow_404: bool = False,
    ) -> httpx.Response:
        token = self._auth.get_installation_token(
            installation_id=installation_id,
            owner=owner,
            repo=repo,
        )
        for attempt in range(self._config.max_retries + 1):
            headers = {
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": self._config.api_version,
            }
            try:
                resp = self._http.request(
                    method,
                    path,
                    params=params,
                    json=json_body,
                    headers=headers,
                )
            except (httpx.TimeoutException, httpx.NetworkError) as exc:
                if attempt < self._config.max_retries:
                    self._sleep(min(2.0 * (2**attempt), 30.0))
                    continue
                raise GitHubAPIError(f"GitHub API network error: {exc}") from exc

            # Refresh token once if expired mid-run.
            if resp.status_code == 401 and attempt == 0:
                token = self._auth.get_installation_token(
                    installation_id=installation_id,
                    owner=owner,
                    repo=repo,
                    force_refresh=True,
                )
                continue

            if resp.status_code in RETRYABLE_GITHUB_STATUSES and attempt < self._config.max_retries:
                retry_after = resp.headers.get("Retry-After")
                delay = float(retry_after) if retry_after and retry_after.isdigit() else 2.0 * (2**attempt)
                self._sleep(min(delay, 60.0))
                continue

            if resp.status_code == 404 and allow_404:
                return resp

            if resp.status_code >= 400:
                message = self._extract_error_message(resp)
                raise GitHubAPIError(
                    f"GitHub API {method} {path} failed (HTTP {resp.status_code}): {message}",
                    status_code=resp.status_code,
                )
            return resp

        raise GitHubAPIError(f"GitHub API {method} {path} failed after retries.")

    @staticmethod
    def _extract_error_message(resp: httpx.Response) -> str:
        try:
            data = resp.json()
            if isinstance(data, dict) and data.get("message"):
                return str(data["message"])
        except ValueError:
            pass
        return resp.text[:250]

    @staticmethod
    def _parse_repository(raw: dict[str, Any], installation_id: int | None = None) -> RepositoryInfo:
        owner_raw = raw.get("owner")
        owner_obj: dict[str, Any] = owner_raw if isinstance(owner_raw, dict) else {}
        owner = str(owner_obj.get("login", ""))
        name = str(raw.get("name", ""))
        full_name = str(raw.get("full_name") or f"{owner}/{name}")
        topics_raw = raw.get("topics")
        topics = [str(t) for t in topics_raw] if isinstance(topics_raw, list) else []
        return RepositoryInfo(
            owner=owner,
            name=name,
            full_name=full_name,
            default_branch=str(raw.get("default_branch") or "main"),
            private=bool(raw.get("private", False)),
            archived=bool(raw.get("archived", False)),
            disabled=bool(raw.get("disabled", False)),
            fork=bool(raw.get("fork", False)),
            size_kb=int(raw.get("size", 0) or 0),
            description=raw.get("description") if isinstance(raw.get("description"), str) else None,
            language=raw.get("language") if isinstance(raw.get("language"), str) else None,
            topics=topics,
            html_url=str(raw.get("html_url", "")),
            installation_id=installation_id,
        )

    def list_installation_repositories(
        self,
        installation_id: int | None = None,
    ) -> list[RepositoryInfo]:
        """List all repositories accessible to the authorized GitHub App installation."""
        inst_id = installation_id if installation_id is not None else self._auth.resolve_installation_id()
        repos: list[RepositoryInfo] = []
        page = 1
        while True:
            resp = self._request(
                "GET",
                "/installation/repositories",
                installation_id=inst_id,
                params={"per_page": 100, "page": page},
            )
            body = resp.json()
            items = body.get("repositories", []) if isinstance(body, dict) else []
            if not isinstance(items, list) or not items:
                break
            for item in items:
                if isinstance(item, dict):
                    repos.append(self._parse_repository(item, installation_id=inst_id))
            if len(items) < 100:
                break
            page += 1
        return repos

    def get_repository(self, owner: str, repo: str, installation_id: int | None = None) -> RepositoryInfo:
        """Fetch metadata for a single repository."""
        inst_id = (
            installation_id
            if installation_id is not None
            else self._auth.resolve_installation_id(owner=owner, repo=repo)
        )
        resp = self._request(
            "GET",
            f"/repos/{owner}/{repo}",
            installation_id=inst_id,
            owner=owner,
            repo=repo,
        )
        raw = resp.json()
        if not isinstance(raw, dict):
            raise GitHubAPIError(f"Invalid repository payload for {owner}/{repo}")
        return self._parse_repository(raw, installation_id=inst_id)

    def get_branch_head_sha(
        self,
        owner: str,
        repo: str,
        branch: str,
        installation_id: int | None = None,
    ) -> str:
        """Return the HEAD commit SHA for a branch."""
        encoded_branch = quote(branch, safe="")
        resp = self._request(
            "GET",
            f"/repos/{owner}/{repo}/git/ref/heads/{encoded_branch}",
            installation_id=installation_id,
            owner=owner,
            repo=repo,
        )
        data = resp.json()
        obj = data.get("object") if isinstance(data, dict) else None
        if not isinstance(obj, dict) or not obj.get("sha"):
            raise GitHubAPIError(f"Branch ref missing commit SHA for {owner}/{repo}@{branch}")
        return str(obj["sha"])

    def get_tree_paths(
        self,
        owner: str,
        repo: str,
        ref_sha: str,
        installation_id: int | None = None,
    ) -> list[str]:
        """List blob paths in the repository tree recursively."""
        resp = self._request(
            "GET",
            f"/repos/{owner}/{repo}/git/trees/{ref_sha}",
            installation_id=installation_id,
            owner=owner,
            repo=repo,
            params={"recursive": "1"},
        )
        data = resp.json()
        tree = data.get("tree", []) if isinstance(data, dict) else []
        paths: list[str] = []
        if isinstance(tree, list):
            for entry in tree:
                if isinstance(entry, dict) and entry.get("type") == "blob" and entry.get("path"):
                    paths.append(str(entry["path"]))
        return sorted(paths)

    def get_file_content(
        self,
        owner: str,
        repo: str,
        path: str,
        ref: str,
        installation_id: int | None = None,
    ) -> str | None:
        """Fetch UTF-8 text content for a single file, or None if missing/non-text."""
        encoded_path = quote(path, safe="/")
        resp = self._request(
            "GET",
            f"/repos/{owner}/{repo}/contents/{encoded_path}",
            installation_id=installation_id,
            owner=owner,
            repo=repo,
            params={"ref": ref},
            allow_404=True,
        )
        if resp.status_code == 404:
            return None
        data = resp.json()
        if not isinstance(data, dict) or data.get("type") != "file":
            return None
        encoded = data.get("content")
        if not isinstance(encoded, str):
            return None
        if data.get("encoding") == "base64":
            raw_bytes = base64.b64decode(encoded)
            if b"\x00" in raw_bytes:
                return None
            return raw_bytes.decode("utf-8", errors="replace")
        return encoded

    def commit_files_to_branch(
        self,
        *,
        owner: str,
        repo: str,
        branch: str,
        base_commit_sha: str,
        changes: list[PlannedFileChange],
        commit_message: str,
        author_name: str,
        author_email: str,
        installation_id: int | None = None,
    ) -> str:
        """Atomically commit validated file changes directly to `branch` without force-push.

        Uses the Git Data API (blob -> tree -> commit -> fast-forward ref update with `force=False`).
        Never bypasses branch protection rules.
        """
        active_changes = [c for c in changes if c.action != "unchanged"]
        if not active_changes:
            raise ValueError("No active changes to commit.")

        # 1. Fetch base commit's tree SHA
        base_commit_resp = self._request(
            "GET",
            f"/repos/{owner}/{repo}/git/commits/{base_commit_sha}",
            installation_id=installation_id,
            owner=owner,
            repo=repo,
        )
        base_commit = base_commit_resp.json()
        base_tree_sha = str(base_commit["tree"]["sha"])

        # 2. Create UTF-8 blobs for each allowlisted file
        tree_entries: list[dict[str, str]] = []
        for change in active_changes:
            blob_resp = self._request(
                "POST",
                f"/repos/{owner}/{repo}/git/blobs",
                installation_id=installation_id,
                owner=owner,
                repo=repo,
                json_body={"content": change.new_content, "encoding": "utf-8"},
            )
            blob_sha = str(blob_resp.json()["sha"])
            tree_entries.append(
                {
                    "path": change.path,
                    "mode": "100644",
                    "type": "blob",
                    "sha": blob_sha,
                }
            )

        # 3. Create new tree layered onto base tree
        tree_resp = self._request(
            "POST",
            f"/repos/{owner}/{repo}/git/trees",
            installation_id=installation_id,
            owner=owner,
            repo=repo,
            json_body={"base_tree": base_tree_sha, "tree": tree_entries},
        )
        new_tree_sha = str(tree_resp.json()["sha"])

        # 4. Create commit object referencing base_commit_sha
        commit_resp = self._request(
            "POST",
            f"/repos/{owner}/{repo}/git/commits",
            installation_id=installation_id,
            owner=owner,
            repo=repo,
            json_body={
                "message": commit_message,
                "tree": new_tree_sha,
                "parents": [base_commit_sha],
                "author": {"name": author_name, "email": author_email},
            },
        )
        new_commit_sha = str(commit_resp.json()["sha"])

        # 5. Fast-forward branch ref ONLY (force=False is mandatory and hardcoded)
        encoded_branch = quote(branch, safe="")
        try:
            self._request(
                "PATCH",
                f"/repos/{owner}/{repo}/git/refs/heads/{encoded_branch}",
                installation_id=installation_id,
                owner=owner,
                repo=repo,
                json_body={"sha": new_commit_sha, "force": False},
            )
        except GitHubAPIError as exc:
            lowered = str(exc).lower()
            markers = (
                "protected",
                "rule",
                "fast forward",
                "update is not a fast forward",
                "required status",
            )
            if exc.status_code in {403, 409, 422} and any(marker in lowered for marker in markers):
                raise BranchProtectionError(
                    f"Direct commit blocked by branch protection or concurrent update on "
                    f"{owner}/{repo}@{branch}: {exc}",
                    status_code=exc.status_code,
                ) from exc
            raise

        return new_commit_sha

    def get_commit_details(
        self,
        owner: str,
        repo: str,
        commit_sha: str,
        installation_id: int | None = None,
    ) -> tuple[list[str], list[str]]:
        """Fetch parent SHAs and modified file paths for commit verification."""
        resp = self._request(
            "GET",
            f"/repos/{owner}/{repo}/commits/{commit_sha}",
            installation_id=installation_id,
            owner=owner,
            repo=repo,
        )
        data = resp.json()
        parents = [str(p["sha"]) for p in data.get("parents", []) if isinstance(p, dict) and p.get("sha")]
        files = [
            str(f["filename"]) for f in data.get("files", []) if isinstance(f, dict) and f.get("filename")
        ]
        return parents, files
