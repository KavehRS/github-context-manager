"""Structured, redacted audit logging (JSON Lines) plus a human-readable run summary."""

from __future__ import annotations

import json
import logging
import os
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from gcm.safety import SafetyEngine

log = logging.getLogger("gcm")


def utcnow_iso() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _redact_value(value: Any) -> Any:
    if isinstance(value, str):
        return SafetyEngine.redact(value)[0]
    if isinstance(value, dict):
        return {k: _redact_value(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_redact_value(v) for v in value]
    return value


class AuditLogger:
    def __init__(self, directory: str | os.PathLike[str], run_id: str, *, extra_secrets: list[str] | None = None):
        self.run_id = run_id
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.path = self.directory / f"audit-{run_id}.jsonl"
        self._lock = threading.Lock()
        self._secrets = [s for s in (extra_secrets or []) if s and len(s) >= 8]
        self.events: list[dict[str, Any]] = []

    def _scrub(self, value: Any) -> Any:
        value = _redact_value(value)
        if not self._secrets:
            return value
        text = json.dumps(value)
        for secret in self._secrets:
            text = text.replace(json.dumps(secret)[1:-1], "[REDACTED]")
        return json.loads(text)

    def event(self, kind: str, *, repo: str | None = None, level: str = "info", **data: Any) -> dict[str, Any]:
        record: dict[str, Any] = {"ts": utcnow_iso(), "run_id": self.run_id, "event": kind, "level": level}
        if repo:
            record["repo"] = repo
        record.update(data)
        record = self._scrub(record)
        with self._lock:
            self.events.append(record)
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, ensure_ascii=False, sort_keys=False) + "\n")
        message = f"[{kind}]" + (f" {repo}" if repo else "")
        detail = data.get("reason") or data.get("message")
        if detail:
            message += f": {self._scrub(detail)}"
        getattr(log, level if level in {"debug", "info", "warning", "error"} else "info")(message)
        return record

    def write_summary(self, summary: dict[str, Any], markdown: str) -> Path:
        summary = self._scrub(summary)
        out = self.directory / f"summary-{self.run_id}.json"
        out.write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        (self.directory / f"summary-{self.run_id}.md").write_text(self._scrub(markdown), encoding="utf-8")
        step_summary = os.environ.get("GITHUB_STEP_SUMMARY")
        if step_summary:
            with open(step_summary, "a", encoding="utf-8") as fh:
                fh.write(self._scrub(markdown) + "\n")
        return out
