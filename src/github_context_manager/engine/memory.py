"""Independent repository-level memory generation and deterministic Markdown/JSON rendering."""

from __future__ import annotations

import json

from github_context_manager import __version__
from github_context_manager.engine.collector import format_snapshot_for_prompt
from github_context_manager.grok.client import GrokClient
from github_context_manager.grok.schemas import REPOSITORY_MEMORY_SCHEMA
from github_context_manager.models import (
    ProjectClassification,
    RepositoryMemory,
    RepoSnapshot,
    TokenUsage,
)
from github_context_manager.prompts.loader import PromptLoader

MEMORY_SCHEMA_VERSION = "1.0"


def render_memory_markdown(
    repo_full_name: str,
    classification: ProjectClassification,
    memory: RepositoryMemory,
    source_fingerprint: str,
) -> str:
    """Render `.context/MEMORY.md` deterministically (no volatile timestamps)."""
    lines: list[str] = [
        f"# Repository Memory — `{repo_full_name}`",
        "",
        (
            "> Managed automatically by **GitHub Context Manager**. "
            "This memory is strictly scoped to this repository."
        ),
        "",
        "## Classification",
        "",
        f"- **Project Type**: `{classification.project_type}`",
        f"- **Primary Language**: `{classification.primary_language}`",
        f"- **Languages**: {', '.join(f'`{lang}`' for lang in classification.languages) or '`unknown`'}",
        (
            "- **Frameworks / Stack**: "
            f"{', '.join(f'`{fw}`' for fw in classification.frameworks) or 'None detected'}"
        ),
        f"- **Architecture Style**: `{classification.architecture_style}`",
        f"- **Maturity**: `{classification.maturity}`",
        f"- **Source Fingerprint**: `{source_fingerprint[:16]}`",
        "",
        "## Overview",
        "",
        memory.overview.strip(),
        "",
        "## Architecture Summary",
        "",
        memory.architecture_summary.strip(),
        "",
        "## Key Modules",
        "",
    ]

    if memory.key_modules:
        lines.append("| Path | Responsibility |")
        lines.append("| --- | --- |")
        for mod in memory.key_modules:
            clean_resp = mod.responsibility.replace("\n", " ").replace("|", "\\|").strip()
            lines.append(f"| `{mod.path}` | {clean_resp} |")
    else:
        lines.append("_No key modules identified yet._")

    def _append_bullet_section(title: str, items: list[str], empty_text: str) -> None:
        lines.extend(["", f"## {title}", ""])
        if items:
            for item in items:
                lines.append(f"- {item.strip()}")
        else:
            lines.append(f"_{empty_text}_")

    _append_bullet_section("Observed Conventions", memory.conventions, "No explicit conventions recorded.")
    _append_bullet_section(
        "Dependencies & Integrations",
        memory.dependencies_and_integrations,
        "No external dependencies detected.",
    )
    _append_bullet_section(
        "Operational & Build Notes",
        memory.operational_notes,
        "No operational commands observed.",
    )
    _append_bullet_section(
        "Open Questions & Gaps",
        memory.open_questions_and_gaps,
        "No open gaps flagged.",
    )

    if classification.risk_flags:
        _append_bullet_section("Risk Flags", classification.risk_flags, "")

    lines.extend(
        [
            "",
            "## Change Summary",
            "",
            memory.change_summary.strip(),
            "",
        ]
    )
    return "\n".join(lines)


def render_context_json(
    snapshot: RepoSnapshot,
    classification: ProjectClassification,
    memory: RepositoryMemory,
    model_name: str,
) -> str:
    """Render `.context/context.json` as deterministic, machine-readable repository metadata."""
    payload = {
        "schema_version": MEMORY_SCHEMA_VERSION,
        "generator": f"github-context-manager/{__version__}",
        "model": model_name,
        "repository": snapshot.repo.full_name,
        "default_branch": snapshot.default_branch,
        "source_fingerprint": snapshot.source_fingerprint,
        "classification": classification.model_dump(mode="json"),
        "memory": memory.model_dump(mode="json"),
    }
    return json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


class MemoryGenerator:
    """Generates independent repository-level memory via Grok structured outputs."""

    def __init__(self, grok_client: GrokClient, prompt_loader: PromptLoader) -> None:
        self._grok = grok_client
        self._prompts = prompt_loader

    def generate(
        self,
        snapshot: RepoSnapshot,
        classification: ProjectClassification,
    ) -> tuple[RepositoryMemory, TokenUsage]:
        """Generate structured RepositoryMemory for a single repository."""
        existing_mem = snapshot.existing_context_files.get(".context/MEMORY.md", "(none)")
        user_prompt = self._prompts.render(
            "generate_memory.md",
            classification_json=classification.model_dump_json(indent=2),
            existing_memory=existing_mem,
            repository_snapshot=format_snapshot_for_prompt(snapshot),
        )
        memory, resp = self._grok.create_structured(
            system_prompt=self._prompts.system_prompt(),
            user_prompt=user_prompt,
            schema_name="repository_memory",
            json_schema=REPOSITORY_MEMORY_SCHEMA,
            response_model=RepositoryMemory,
            operation="generate_memory",
            repository=snapshot.repo.full_name,
            prompt_cache_key=self._prompts.prompt_cache_key("memory"),
        )
        return memory, resp.usage
