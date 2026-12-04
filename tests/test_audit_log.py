"""Tests for AuditLogger secret redaction and Markdown summary generation."""

from __future__ import annotations

import json
from pathlib import Path

from github_context_manager.models import (
    ExecutionMode,
    RepoRunStatus,
    RepositoryRunResult,
    RunSummary,
)
from github_context_manager.observability.audit_log import AuditLogger


def test_audit_logger_redacts_secrets_and_writes_summary(tmp_path: Path) -> None:
    logger = AuditLogger(tmp_path, "test-run-001", redact_secrets_enabled=True)
    fake_secret = "xai-" + "S3cr3tValu3AbCdEfGhIjKlMnOpQr"

    logger.record(
        "test_event",
        repository="KavehRS/demo",
        details={"message": f"Accidentally saw {fake_secret}"},
    )

    lines = logger.jsonl_path.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1
    entry = json.loads(lines[0])
    assert fake_secret not in lines[0]
    assert "[REDACTED:xai_api_key]" in entry["details"]["message"]

    summary = RunSummary(
        run_id="test-run-001",
        mode=ExecutionMode.AUDIT,
        model="grok-4.7",
        repositories_discovered=1,
        repositories_processed=1,
        results=[
            RepositoryRunResult(
                repository="KavehRS/demo",
                default_branch="main",
                mode=ExecutionMode.AUDIT,
                status=RepoRunStatus.AUDITED,
                total_cost_usd=0.0012,
            )
        ],
        total_cost_usd=0.0012,
    )
    logger.write_summary(summary)
    assert logger.summary_json_path.is_file()
    md = logger.summary_md_path.read_text(encoding="utf-8")
    assert "test-run-001" in md
    assert "KavehRS/demo" in md
