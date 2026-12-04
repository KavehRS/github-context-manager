"""End-to-end mocked ContextEngine tests covering audit, sync, safety blocking, and idempotency."""

from __future__ import annotations

import base64
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

from github_context_manager.config import AppConfig
from github_context_manager.engine.orchestrator import ContextEngine
from github_context_manager.github.auth import GitHubAppAuth
from github_context_manager.github.client import GitHubClient
from github_context_manager.grok.client import GrokClient
from github_context_manager.models import (
    DiscoveryMode,
    ExecutionMode,
    RepoRunStatus,
    RepositoryPolicy,
)
from github_context_manager.safety.validator import USER_OVERRIDE_END, USER_OVERRIDE_START
from tests.conftest import make_grok_response_payload

CLASSIFICATION_OBJ: dict[str, Any] = {
    "project_type": "backend-service",
    "primary_language": "Python",
    "languages": ["Python"],
    "frameworks": ["FastAPI", "Pydantic"],
    "architecture_style": "layered-rest-api",
    "maturity": "active",
    "confidence": 0.91,
    "key_entrypoints": ["src/app.py"],
    "risk_flags": [],
    "summary": "Python FastAPI backend service.",
}

MEMORY_OBJ: dict[str, Any] = {
    "overview": "Backend API service written in Python.",
    "architecture_summary": "Modular package with src/app.py entrypoint.",
    "key_modules": [{"path": "src/app.py", "responsibility": "Main FastAPI application."}],
    "conventions": ["Strict type hints", "Pytest unit suite"],
    "dependencies_and_integrations": ["FastAPI", "Pydantic"],
    "operational_notes": ["Run pytest before deploying."],
    "open_questions_and_gaps": [],
    "change_summary": "Initial repository memory baseline.",
}

MASTER_PROMPT_OBJ: dict[str, Any] = {
    "role_definition": "Act as a Senior Python Backend Engineer for this FastAPI service.",
    "repository_purpose": "Deliver reliable HTTP APIs.",
    "tech_stack_and_constraints": ["Python 3.12", "FastAPI", "Pydantic v2"],
    "coding_standards": ["Use strict mypy typing."],
    "testing_and_validation": ["Run pytest."],
    "protected_boundaries": ["Do not expose credentials."],
    "workflow_instructions": ["Inspect code before editing."],
    "non_goals_and_guardrails": ["Never force push to main."],
}


def _build_mock_stack(
    *,
    tmp_path: Path,
    test_rsa_keypair: tuple[str, str],
    repo_files: dict[str, str],
    grok_memory_override: dict[str, Any] | None = None,
    block_branch_protection: bool = False,
) -> tuple[AppConfig, GitHubClient, GrokClient, list[dict[str, Any]]]:
    private_pem, _ = test_rsa_keypair
    expires = (datetime.now(UTC) + timedelta(hours=1)).isoformat().replace("+00:00", "Z")
    committed_blobs: list[dict[str, Any]] = []
    committed_paths: list[str] = []

    def gh_handler(request: httpx.Request) -> httpx.Response:
        p = request.url.path
        m = request.method
        if m == "POST" and p == "/app/installations/10/access_tokens":
            return httpx.Response(
                201,
                json={"token": "ghs_mock", "expires_at": expires, "permissions": {"contents": "write"}},
            )
        if m == "GET" and p == "/repos/KavehRS/demo-api":
            return httpx.Response(
                200,
                json={
                    "name": "demo-api",
                    "full_name": "KavehRS/demo-api",
                    "owner": {"login": "KavehRS"},
                    "default_branch": "main",
                    "private": False,
                    "archived": False,
                    "disabled": False,
                    "fork": False,
                    "size": 100,
                    "language": "Python",
                    "topics": ["fastapi"],
                },
            )
        if m == "GET" and p == "/repos/KavehRS/demo-api/git/ref/heads/main":
            return httpx.Response(200, json={"object": {"sha": "headsha111"}})
        if m == "GET" and p == "/repos/KavehRS/demo-api/git/trees/headsha111":
            return httpx.Response(
                200,
                json={"tree": [{"path": path, "type": "blob"} for path in repo_files]},
            )
        if m == "GET" and p.startswith("/repos/KavehRS/demo-api/contents/"):
            rel = p.removeprefix("/repos/KavehRS/demo-api/contents/")
            if rel in repo_files:
                encoded = base64.b64encode(repo_files[rel].encode("utf-8")).decode("ascii")
                return httpx.Response(
                    200,
                    json={"type": "file", "encoding": "base64", "content": encoded},
                )
            return httpx.Response(404)
        if m == "GET" and p == "/repos/KavehRS/demo-api/git/commits/headsha111":
            return httpx.Response(200, json={"sha": "headsha111", "tree": {"sha": "basetree111"}})
        if m == "POST" and p == "/repos/KavehRS/demo-api/git/blobs":
            body = json.loads(request.content.decode("utf-8"))
            committed_blobs.append(body)
            return httpx.Response(201, json={"sha": f"blob_{len(committed_blobs)}"})
        if m == "POST" and p == "/repos/KavehRS/demo-api/git/trees":
            body = json.loads(request.content.decode("utf-8"))
            committed_paths[:] = [entry["path"] for entry in body["tree"]]
            return httpx.Response(201, json={"sha": "newtree222"})
        if m == "POST" and p == "/repos/KavehRS/demo-api/git/commits":
            return httpx.Response(201, json={"sha": "newcommit333"})
        if m == "PATCH" and p == "/repos/KavehRS/demo-api/git/refs/heads/main":
            if block_branch_protection:
                return httpx.Response(422, json={"message": "Protected branch rules declined push"})
            return httpx.Response(200, json={"object": {"sha": "newcommit333"}})
        if m == "GET" and p == "/repos/KavehRS/demo-api/commits/newcommit333":
            return httpx.Response(
                200,
                json={
                    "sha": "newcommit333",
                    "parents": [{"sha": "headsha111"}],
                    "files": [{"filename": path} for path in committed_paths],
                },
            )
        return httpx.Response(404, json={"message": f"Unhandled {m} {p}"})

    def grok_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        schema_name = body["text"]["format"]["name"]
        if schema_name == "project_classification":
            payload = CLASSIFICATION_OBJ
        elif schema_name == "repository_memory":
            payload = grok_memory_override or MEMORY_OBJ
        else:
            payload = MASTER_PROMPT_OBJ
        return httpx.Response(200, json=make_grok_response_payload(payload))

    cfg = AppConfig()
    cfg.github.discovery_mode = DiscoveryMode.EXPLICIT
    cfg.discovery.include = ["KavehRS/demo-api"]
    cfg.observability.audit_log_dir = str(tmp_path / "audit-reports")

    gh_http = httpx.Client(base_url="https://api.github.com", transport=httpx.MockTransport(gh_handler))
    auth = GitHubAppAuth(
        app_id="1",
        private_key=private_pem,
        installation_id=10,
        http_client=gh_http,
    )
    gh_client = GitHubClient(cfg.github, auth, http_client=gh_http)
    grok_http = httpx.Client(base_url="https://api.x.ai/v1", transport=httpx.MockTransport(grok_handler))
    grok_client = GrokClient(cfg.grok, api_key="test-key", http_client=grok_http)
    return cfg, gh_client, grok_client, committed_blobs


def test_engine_audit_mode_makes_zero_commits(
    tmp_path: Path,
    test_rsa_keypair: tuple[str, str],
) -> None:
    repo_files = {
        "README.md": "# Demo API\n",
        "src/app.py": "print('hello')\n",
        ".env": "SECRET_KEY=supersecretvalue123456\n",
    }
    cfg, gh, grok, blobs = _build_mock_stack(
        tmp_path=tmp_path,
        test_rsa_keypair=test_rsa_keypair,
        repo_files=repo_files,
    )

    engine = ContextEngine(config=cfg, github_client=gh, grok_client=grok)
    summary = engine.run(mode=ExecutionMode.AUDIT)

    assert summary.repositories_processed == 1
    assert summary.repositories_synchronized == 0
    assert summary.results[0].status == RepoRunStatus.AUDITED
    assert summary.results[0].classification is not None
    assert summary.results[0].classification.project_type == "backend-service"
    assert blobs == []
    assert engine.audit_logger.jsonl_path.is_file()
    assert engine.audit_logger.summary_md_path.is_file()


def test_engine_synchronize_commits_allowlisted_files_and_preserves_overrides(
    tmp_path: Path,
    test_rsa_keypair: tuple[str, str],
) -> None:
    custom_override = "Always keep API v1 backwards compatible."
    existing_mp = f"# Old Master Prompt\n{USER_OVERRIDE_START}\n{custom_override}\n{USER_OVERRIDE_END}\n"
    repo_files = {
        "README.md": "# Demo API\n",
        "src/app.py": "print('hello')\n",
        ".context/MASTER_PROMPT.md": existing_mp,
    }
    cfg, gh, grok, blobs = _build_mock_stack(
        tmp_path=tmp_path,
        test_rsa_keypair=test_rsa_keypair,
        repo_files=repo_files,
    )
    cfg.execution.allow_writes = True
    cfg.discovery.repository_policies["KavehRS/demo-api"] = RepositoryPolicy(
        mode=ExecutionMode.SYNCHRONIZE,
        sync_enabled=True,
    )

    engine = ContextEngine(config=cfg, github_client=gh, grok_client=grok)
    summary = engine.run(mode=ExecutionMode.SYNCHRONIZE)

    assert summary.repositories_synchronized == 1
    res = summary.results[0]
    assert res.status == RepoRunStatus.SYNCHRONIZED
    assert res.commit_sha == "newcommit333"
    assert res.commit_verification is not None
    assert res.commit_verification.verified is True
    assert len(blobs) == 3

    mp_blobs = [b["content"] for b in blobs if "# Master Prompt" in b["content"]]
    assert len(mp_blobs) == 1
    assert custom_override in mp_blobs[0]


def test_engine_blocks_commit_when_llm_output_contains_secret(
    tmp_path: Path,
    test_rsa_keypair: tuple[str, str],
) -> None:
    leaked = dict(MEMORY_OBJ)
    leaked["overview"] = "Leaked key: xai-" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4"

    cfg, gh, grok, blobs = _build_mock_stack(
        tmp_path=tmp_path,
        test_rsa_keypair=test_rsa_keypair,
        repo_files={"README.md": "# Demo\n"},
        grok_memory_override=leaked,
    )
    cfg.execution.allow_writes = True
    cfg.discovery.repository_policies["KavehRS/demo-api"] = RepositoryPolicy(
        mode=ExecutionMode.SYNCHRONIZE,
        sync_enabled=True,
    )

    engine = ContextEngine(config=cfg, github_client=gh, grok_client=grok)
    summary = engine.run(mode=ExecutionMode.SYNCHRONIZE)

    assert summary.repositories_synchronized == 0
    assert summary.repositories_blocked == 1
    assert summary.results[0].status == RepoRunStatus.BLOCKED_SAFETY
    assert blobs == []


def test_engine_handles_branch_protection_cleanly(
    tmp_path: Path,
    test_rsa_keypair: tuple[str, str],
) -> None:
    cfg, gh, grok, _ = _build_mock_stack(
        tmp_path=tmp_path,
        test_rsa_keypair=test_rsa_keypair,
        repo_files={"README.md": "# Demo\n"},
        block_branch_protection=True,
    )
    cfg.execution.allow_writes = True
    cfg.discovery.repository_policies["KavehRS/demo-api"] = RepositoryPolicy(
        mode=ExecutionMode.SYNCHRONIZE,
        sync_enabled=True,
    )

    engine = ContextEngine(config=cfg, github_client=gh, grok_client=grok)
    summary = engine.run(mode=ExecutionMode.SYNCHRONIZE)

    assert summary.repositories_synchronized == 0
    assert summary.repositories_blocked == 1
    assert summary.results[0].status == RepoRunStatus.BLOCKED_BRANCH_PROTECTION


def test_engine_skips_unchanged_fingerprint_with_zero_llm_calls(
    tmp_path: Path,
    test_rsa_keypair: tuple[str, str],
) -> None:
    # First run dry-run to capture the rendered context files & exact fingerprint.
    initial_files = {"README.md": "# Demo API\n", "src/app.py": "print('hello')\n"}
    cfg1, gh1, grok1, _ = _build_mock_stack(
        tmp_path=tmp_path,
        test_rsa_keypair=test_rsa_keypair,
        repo_files=initial_files,
    )
    first_summary = ContextEngine(config=cfg1, github_client=gh1, grok_client=grok1).run(
        mode=ExecutionMode.SYNCHRONIZE,
        dry_run=True,
    )
    rendered = {c.path: c.new_content for c in first_summary.results[0].planned_changes}

    # Second run with those exact `.context/` files already present in the repository.
    second_files = {**initial_files, **rendered}
    cfg2, gh2, grok2, blobs2 = _build_mock_stack(
        tmp_path=tmp_path,
        test_rsa_keypair=test_rsa_keypair,
        repo_files=second_files,
    )
    second_summary = ContextEngine(config=cfg2, github_client=gh2, grok_client=grok2).run(
        mode=ExecutionMode.SYNCHRONIZE,
        dry_run=False,
        allow_writes_override=True,
    )
    assert second_summary.repositories_unchanged == 1
    assert second_summary.results[0].status == RepoRunStatus.UNCHANGED
    assert second_summary.total_input_tokens == 0
    assert blobs2 == []
