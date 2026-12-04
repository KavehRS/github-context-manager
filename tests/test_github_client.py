"""Mocked tests for GitHubClient including atomic direct commits, no force-push, and branch protection."""

from __future__ import annotations

import base64
import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from github_context_manager.config import GitHubConfig
from github_context_manager.github.auth import GitHubAppAuth
from github_context_manager.github.client import BranchProtectionError, GitHubClient
from github_context_manager.safety.validator import build_planned_change


def _make_auth(test_rsa_keypair: tuple[str, str]) -> GitHubAppAuth:
    private_pem, _ = test_rsa_keypair
    expires = (datetime.now(UTC) + timedelta(hours=1)).isoformat().replace("+00:00", "Z")

    def auth_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            201,
            json={"token": "ghs_test_install_token", "expires_at": expires, "permissions": {}},
        )

    return GitHubAppAuth(
        app_id="1",
        private_key=private_pem,
        installation_id=10,
        http_client=httpx.Client(
            base_url="https://api.github.com",
            transport=httpx.MockTransport(auth_handler),
        ),
    )


def test_atomic_commit_never_uses_force_push(test_rsa_keypair: tuple[str, str]) -> None:
    patch_payloads: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        p = request.url.path
        m = request.method
        if m == "GET" and p == "/repos/acme/demo/git/commits/base111":
            return httpx.Response(200, json={"sha": "base111", "tree": {"sha": "tree000"}})
        if m == "POST" and p == "/repos/acme/demo/git/blobs":
            return httpx.Response(201, json={"sha": "blob123"})
        if m == "POST" and p == "/repos/acme/demo/git/trees":
            return httpx.Response(201, json={"sha": "tree999"})
        if m == "POST" and p == "/repos/acme/demo/git/commits":
            return httpx.Response(201, json={"sha": "commit999"})
        if m == "PATCH" and p == "/repos/acme/demo/git/refs/heads/main":
            patch_payloads.append(json.loads(request.content.decode("utf-8")))
            return httpx.Response(200, json={"ref": "refs/heads/main", "object": {"sha": "commit999"}})
        return httpx.Response(404)

    auth = _make_auth(test_rsa_keypair)
    http = httpx.Client(base_url="https://api.github.com", transport=httpx.MockTransport(handler))
    client = GitHubClient(GitHubConfig(), auth, http_client=http)

    change = build_planned_change(".context/MEMORY.md", "# Memory\n", None)
    sha = client.commit_files_to_branch(
        owner="acme",
        repo="demo",
        branch="main",
        base_commit_sha="base111",
        changes=[change],
        commit_message="chore(context): sync [skip ci]",
        author_name="bot",
        author_email="bot@example.com",
    )

    assert sha == "commit999"
    assert len(patch_payloads) == 1
    assert patch_payloads[0] == {"sha": "commit999", "force": False}


def test_branch_protection_rejection_raises_specific_error(test_rsa_keypair: tuple[str, str]) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        p = request.url.path
        m = request.method
        if m == "GET" and p.endswith("/git/commits/base111"):
            return httpx.Response(200, json={"sha": "base111", "tree": {"sha": "tree000"}})
        if m == "POST" and p.endswith("/git/blobs"):
            return httpx.Response(201, json={"sha": "blob123"})
        if m == "POST" and p.endswith("/git/trees"):
            return httpx.Response(201, json={"sha": "tree999"})
        if m == "POST" and p.endswith("/git/commits"):
            return httpx.Response(201, json={"sha": "commit999"})
        if m == "PATCH" and p.endswith("/git/refs/heads/main"):
            return httpx.Response(
                422,
                json={"message": "Protected branch hook declined / required status checks"},
            )
        return httpx.Response(404)

    auth = _make_auth(test_rsa_keypair)
    http = httpx.Client(base_url="https://api.github.com", transport=httpx.MockTransport(handler))
    client = GitHubClient(GitHubConfig(), auth, http_client=http)

    change = build_planned_change(".context/MEMORY.md", "# Memory\n", None)
    with pytest.raises(BranchProtectionError):
        client.commit_files_to_branch(
            owner="acme",
            repo="demo",
            branch="main",
            base_commit_sha="base111",
            changes=[change],
            commit_message="chore(context): sync [skip ci]",
            author_name="bot",
            author_email="bot@example.com",
        )


def test_get_file_content_decodes_base64_and_handles_404(test_rsa_keypair: tuple[str, str]) -> None:
    encoded = base64.b64encode(b"# Hello\n").decode("ascii")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/repos/acme/demo/contents/README.md":
            return httpx.Response(200, json={"type": "file", "encoding": "base64", "content": encoded})
        return httpx.Response(404)

    auth = _make_auth(test_rsa_keypair)
    http = httpx.Client(base_url="https://api.github.com", transport=httpx.MockTransport(handler))
    client = GitHubClient(GitHubConfig(), auth, http_client=http)

    assert client.get_file_content("acme", "demo", "README.md", "main") == "# Hello\n"
    assert client.get_file_content("acme", "demo", "MISSING.md", "main") is None
