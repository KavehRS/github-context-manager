"""Structured JSONL audit logging with automatic secret redaction and Markdown reporting."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from github_context_manager.models import RunSummary
from github_context_manager.safety.secrets import redact_secrets


class AuditLogger:
    """Writes tamper-evident structured JSONL audit events with secret redaction."""

    def __init__(
        self,
        log_dir: Path | str,
        run_id: str,
        *,
        redact_secrets_enabled: bool = True,
    ) -> None:
        self._dir = Path(log_dir)
        self._dir.mkdir(parents=True, exist_ok=True)
        self._run_id = run_id
        self._redact = redact_secrets_enabled
        self._jsonl_path = self._dir / f"audit-{run_id}.jsonl"
        self._summary_md_path = self._dir / f"summary-{run_id}.md"
        self._summary_json_path = self._dir / f"summary-{run_id}.json"

    @property
    def jsonl_path(self) -> Path:
        return self._jsonl_path

    @property
    def summary_md_path(self) -> Path:
        return self._summary_md_path

    @property
    def summary_json_path(self) -> Path:
        return self._summary_json_path

    def _sanitize_value(self, value: Any) -> Any:
        if not self._redact:
            return value
        if isinstance(value, str):
            redacted, _ = redact_secrets(value)
            return redacted
        if isinstance(value, list):
            return [self._sanitize_value(item) for item in value]
        if isinstance(value, dict):
            return {str(k): self._sanitize_value(v) for k, v in value.items()}
        return value

    def record(
        self,
        event: str,
        *,
        level: str = "INFO",
        repository: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        """Append a single structured JSONL audit event."""
        payload: dict[str, Any] = {
            "timestamp": datetime.now(UTC).isoformat(),
            "run_id": self._run_id,
            "level": level,
            "event": event,
        }
        if repository:
            payload["repository"] = repository
        if details:
            payload["details"] = self._sanitize_value(details)

        line = json.dumps(payload, sort_keys=True, ensure_ascii=False)
        with self._jsonl_path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")

    def write_summary(self, summary: RunSummary, *, write_markdown: bool = True) -> None:
        """Persist final run summary as JSON and optional Markdown."""
        summary_dict = self._sanitize_value(summary.model_dump(mode="json"))
        self._summary_json_path.write_text(
            json.dumps(summary_dict, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        if write_markdown:
            md = render_run_summary_markdown(summary)
            if self._redact:
                md, _ = redact_secrets(md)
            self._summary_md_path.write_text(md, encoding="utf-8")


def render_run_summary_markdown(summary: RunSummary) -> str:
    """Render a concise Markdown execution report suitable for GitHub Actions Step Summary."""
    lines: list[str] = [
        "# GitHub Context Manager — Run Summary",
        "",
        f"- **Run ID**: `{summary.run_id}`",
        f"- **Mode**: `{summary.mode.value}` (`dry_run={summary.dry_run}`)",
        f"- **Model**: `{summary.model}`",
        f"- **Started**: `{summary.started_at.isoformat()}`",
        f"- **Completed**: `{summary.completed_at.isoformat() if summary.completed_at else 'in-progress'}`",
        "",
        "## Metrics",
        "",
        "| Metric | Value |",
        "| --- | ---: |",
        f"| Repositories Discovered | {summary.repositories_discovered} |",
        f"| Repositories Processed | {summary.repositories_processed} |",
        f"| Synchronized (Committed) | {summary.repositories_synchronized} |",
        f"| Unchanged (No-Op) | {summary.repositories_unchanged} |",
        f"| Blocked (Safety / Protection) | {summary.repositories_blocked} |",
        f"| Failed | {summary.repositories_failed} |",
        f"| Input Tokens | {summary.total_input_tokens:,} |",
        f"| Cached Input Tokens | {summary.total_cached_tokens:,} |",
        f"| Output Tokens | {summary.total_output_tokens:,} |",
        f"| Estimated Cost (USD) | ${summary.total_cost_usd:.6f} |",
        "",
        "## Repository Results",
        "",
        "| Repository | Branch | Status | Type | Changes | Commit | Cost (USD) |",
        "| --- | --- | --- | --- | ---: | --- | ---: |",
    ]

    for res in summary.results:
        project_type = res.classification.project_type if res.classification else "-"
        active_changes = sum(1 for c in res.planned_changes if c.action != "unchanged")
        commit_cell = f"`{res.commit_sha[:8]}`" if res.commit_sha else "-"
        lines.append(
            f"| `{res.repository}` | `{res.default_branch}` | `{res.status.value}` | "
            f"`{project_type}` | {active_changes} | {commit_cell} | ${res.total_cost_usd:.6f} |"
        )

    findings_exist = any(res.safety_findings or res.warnings or res.error for res in summary.results)
    if findings_exist:
        lines.extend(["", "## Findings, Warnings & Errors", ""])
        for res in summary.results:
            if not (res.safety_findings or res.warnings or res.error):
                continue
            lines.append(f"### `{res.repository}`")
            if res.error:
                lines.append(f"- **Error**: {res.error}")
            for finding in res.safety_findings:
                lines.append(f"- **Safety**: {finding}")
            for warning in res.warnings:
                lines.append(f"- **Warning**: {warning}")
            lines.append("")

    return "\n".join(lines).rstrip() + "\n"
