"""Atomic multi-file commits to a branch through the Git Data API."""

from __future__ import annotations

from dataclasses import dataclass

from gcm.errors import ConflictError
from gcm.github.client import GitHubClient


@dataclass
class CommitResult:
    sha: str
    url: str
    files: list[str]


class Committer:
    def __init__(self, client: GitHubClient):
        self.client = client

    def head(self, owner: str, repo: str, branch: str) -> tuple[str, str]:
        """Return (commit_sha, tree_sha) for the tip of `branch`."""
        ref = self.client.get(f"/repos/{owner}/{repo}/git/ref/heads/{branch}")
        commit_sha = ref["object"]["sha"]
        commit = self.client.get(f"/repos/{owner}/{repo}/git/commits/{commit_sha}")
        return commit_sha, commit["tree"]["sha"]

    def commit_files(self, owner: str, repo: str, branch: str, files: dict[str, str], message: str,
                     *, base_commit: str, base_tree: str) -> CommitResult:
        base = f"/repos/{owner}/{repo}"
        tree = []
        for path, content in sorted(files.items()):
            blob = self.client.post(f"{base}/git/blobs", json={"content": content, "encoding": "utf-8"})
            tree.append({"path": path, "mode": "100644", "type": "blob", "sha": blob["sha"]})
        new_tree = self.client.post(f"{base}/git/trees", json={"base_tree": base_tree, "tree": tree})
        commit = self.client.post(
            f"{base}/git/commits", json={"message": message, "tree": new_tree["sha"], "parents": [base_commit]}
        )
        # force=False makes GitHub reject the update if the branch moved since base_commit.
        self.client.patch(f"{base}/git/refs/heads/{branch}", json={"sha": commit["sha"], "force": False})
        return CommitResult(sha=commit["sha"], url=commit.get("html_url", ""), files=sorted(files))

    def commit_with_retry(self, owner: str, repo: str, branch: str, files: dict[str, str], message: str,
                          *, base_commit: str, base_tree: str, attempts: int = 2) -> CommitResult:
        for attempt in range(attempts):
            try:
                return self.commit_files(
                    owner, repo, branch, files, message, base_commit=base_commit, base_tree=base_tree
                )
            except ConflictError:
                if attempt + 1 >= attempts:
                    raise
                base_commit, base_tree = self.head(owner, repo, branch)
        raise ConflictError(f"Could not update {owner}/{repo}@{branch}")
