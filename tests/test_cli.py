"""Tests for CLI commands and safety gates."""

from __future__ import annotations

import json

import pytest

from github_context_manager.cli import main


def test_cli_validate_config(capsys: pytest.CaptureFixture[str]) -> None:
    rc = main(["validate-config", "--config", "config/context-manager.yaml"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == "valid"
    assert out["grok_model"] == "grok-4.7"


def test_cli_audit_local_current_repo(capsys: pytest.CaptureFixture[str]) -> None:
    rc = main(
        [
            "audit-local",
            "--path",
            ".",
            "--repo-name",
            "KavehRS/github-context-manager",
        ]
    )
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["repository"] == "KavehRS/github-context-manager"
    assert out["classification"]["primary_language"] == "Python"
    assert out["tracked_non_binary_files"] > 0


def test_cli_sync_refuses_without_confirmation_phrase(
    capsys: pytest.CaptureFixture[str],
) -> None:
    rc = main(["sync", "--config", "config/context-manager.yaml"])
    assert rc == 2
    err = capsys.readouterr().err
    assert "SYNCHRONIZE" in err
