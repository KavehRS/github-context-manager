"""Static validation tests for GitHub Actions workflows and GitHub App manifest."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml

WORKFLOWS_DIR = Path(".github/workflows")


def _load_workflow(filename: str) -> dict[str, Any]:
    path = WORKFLOWS_DIR / filename
    assert path.is_file(), f"Missing workflow: {path}"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def test_required_workflows_exist_and_follow_least_privilege() -> None:
    for wf_name in ("audit-all.yml", "synchronize-all.yml", "audit-single.yml", "ci.yml"):
        wf = _load_workflow(wf_name)
        assert wf.get("permissions") == {"contents": "read"}, (
            f"{wf_name} must enforce least-privilege GITHUB_TOKEN permissions"
        )
        assert "concurrency" in wf, f"{wf_name} must define concurrency control"


def test_synchronize_workflow_gates_mass_writes_and_prevents_concurrency_conflicts() -> None:
    wf = _load_workflow("synchronize-all.yml")
    concurrency = wf["concurrency"]
    assert concurrency["cancel-in-progress"] is False

    # PyYAML parses top-level `on` key as boolean True under YAML 1.1
    triggers = wf.get("on") or wf.get(True)
    assert isinstance(triggers, dict)
    assert "workflow_dispatch" in triggers
    assert "schedule" in triggers
    assert "push" not in triggers  # Prevents recursive execution on direct commits

    dispatch_inputs = triggers["workflow_dispatch"]["inputs"]
    assert dispatch_inputs["dry_run"]["default"] is True
    assert "confirm_sync" in dispatch_inputs

    sync_job = wf["jobs"]["synchronize"]
    assert "GCM_SYNC_ENABLED" in str(sync_job.get("if", ""))


def test_github_app_manifest_requests_only_minimum_permissions() -> None:
    manifest = json.loads(Path("docs/github-app-manifest.json").read_text(encoding="utf-8"))
    assert manifest["default_permissions"] == {"metadata": "read", "contents": "write"}
    assert manifest["hook_attributes"]["active"] is False
    assert manifest["public"] is False
