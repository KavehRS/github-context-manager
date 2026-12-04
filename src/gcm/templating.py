"""Sandboxed Jinja2 rendering for prompts and generated documents."""

from __future__ import annotations

import hashlib
from pathlib import Path

from jinja2 import StrictUndefined
from jinja2.sandbox import SandboxedEnvironment

from gcm.errors import ConfigError

_env = SandboxedEnvironment(
    autoescape=False,
    undefined=StrictUndefined,
    keep_trailing_newline=True,
    trim_blocks=True,
    lstrip_blocks=True,
)


def load_template_source(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"Cannot read template {path}: {exc.strerror}") from exc


def render(source: str, **context) -> str:
    try:
        return _env.from_string(source).render(**context)
    except Exception as exc:  # jinja raises a variety of error types
        raise ConfigError(f"Template rendering failed: {exc}") from exc


def sha256(*parts: str) -> str:
    digest = hashlib.sha256()
    for part in parts:
        digest.update(part.encode("utf-8"))
        digest.update(b"\0")
    return digest.hexdigest()
