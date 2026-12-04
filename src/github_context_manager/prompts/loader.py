"""Prompt template loader designed for xAI prompt caching stability."""

from __future__ import annotations

import hashlib
from pathlib import Path
from string import Template

DEFAULT_PROMPTS_DIR = Path("prompts")


class PromptLoader:
    """Loads versioned Markdown prompt templates from disk and builds cache keys."""

    def __init__(self, prompts_dir: Path | str | None = None) -> None:
        self._dir = Path(prompts_dir) if prompts_dir is not None else DEFAULT_PROMPTS_DIR
        self._cache: dict[str, str] = {}

    def _read_template(self, filename: str) -> str:
        if filename not in self._cache:
            path = self._dir / filename
            if not path.exists():
                raise FileNotFoundError(f"Prompt template not found: {path}")
            self._cache[filename] = path.read_text(encoding="utf-8").strip()
        return self._cache[filename]

    def system_prompt(self) -> str:
        """Return the stable system prompt prefix shared across all operations for caching."""
        return self._read_template("system_context_architect.md")

    def render(self, filename: str, **variables: str) -> str:
        """Render a prompt template using safe `$variable` substitution (no brace conflicts)."""
        raw = self._read_template(filename)
        return Template(raw).safe_substitute(**variables)

    def prompt_cache_key(self, namespace: str) -> str:
        """Compute a stable routing key anchored to the system prompt hash and operation family."""
        sys_hash = hashlib.sha256(self.system_prompt().encode("utf-8")).hexdigest()[:12]
        return f"gcm-{namespace}-{sys_hash}"
