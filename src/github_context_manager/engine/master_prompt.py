"""Master Prompt generation and synchronization preserving human override blocks."""

from __future__ import annotations

from github_context_manager.grok.client import GrokClient
from github_context_manager.grok.schemas import MASTER_PROMPT_SCHEMA
from github_context_manager.models import (
    MasterPromptSpec,
    ProjectClassification,
    RepositoryMemory,
    RepoSnapshot,
    TokenUsage,
)
from github_context_manager.prompts.loader import PromptLoader
from github_context_manager.safety.validator import USER_OVERRIDE_END, USER_OVERRIDE_START

DEFAULT_USER_OVERRIDE_BODY = (
    "<!-- Add repository-specific human overrides here. Content between these markers "
    "is automatically preserved across Master Prompt synchronizations. -->"
)


def extract_user_overrides(existing_markdown: str | None) -> str:
    """Extract content between USER_OVERRIDE_START and USER_OVERRIDE_END markers."""
    if not existing_markdown:
        return DEFAULT_USER_OVERRIDE_BODY
    start_idx = existing_markdown.find(USER_OVERRIDE_START)
    end_idx = existing_markdown.find(USER_OVERRIDE_END)
    if start_idx == -1 or end_idx == -1 or end_idx <= start_idx:
        return DEFAULT_USER_OVERRIDE_BODY
    body = existing_markdown[start_idx + len(USER_OVERRIDE_START) : end_idx].strip()
    return body if body else DEFAULT_USER_OVERRIDE_BODY


def render_master_prompt_markdown(
    repo_full_name: str,
    spec: MasterPromptSpec,
    existing_markdown: str | None = None,
) -> str:
    """Render `.context/MASTER_PROMPT.md` while preserving any user-maintained override block."""
    user_override_body = extract_user_overrides(existing_markdown)

    lines: list[str] = [
        f"# Master Prompt — `{repo_full_name}`",
        "",
        (
            "> Managed automatically by **GitHub Context Manager**. "
            "Edit inside the `USER OVERRIDES` block to pin custom instructions."
        ),
        "",
        "## Role & Operating Context",
        "",
        spec.role_definition.strip(),
        "",
        "## Repository Purpose",
        "",
        spec.repository_purpose.strip(),
    ]

    def _section(title: str, items: list[str], empty_note: str) -> None:
        lines.extend(["", f"## {title}", ""])
        if items:
            for item in items:
                lines.append(f"- {item.strip()}")
        else:
            lines.append(f"_{empty_note}_")

    _section(
        "Tech Stack & Constraints",
        spec.tech_stack_and_constraints,
        "No specific tech stack constraints documented.",
    )
    _section("Coding Standards", spec.coding_standards, "Follow repository conventions.")
    _section(
        "Testing & Validation",
        spec.testing_and_validation,
        "Run all available automated tests before proposing changes.",
    )
    _section(
        "Protected Boundaries",
        spec.protected_boundaries,
        "Do not alter security-critical files without explicit approval.",
    )
    _section(
        "Workflow Instructions",
        spec.workflow_instructions,
        "Inspect code before editing and keep diffs minimal and focused.",
    )
    _section(
        "Non-Goals & Guardrails",
        spec.non_goals_and_guardrails,
        "Never commit secrets or bypass review/branch protection rules.",
    )

    lines.extend(
        [
            "",
            "## User Overrides",
            "",
            USER_OVERRIDE_START,
            user_override_body,
            USER_OVERRIDE_END,
            "",
        ]
    )
    return "\n".join(lines)


class MasterPromptSynchronizer:
    """Generates and synchronizes `.context/MASTER_PROMPT.md` using Grok structured output."""

    def __init__(self, grok_client: GrokClient, prompt_loader: PromptLoader) -> None:
        self._grok = grok_client
        self._prompts = prompt_loader

    def generate(
        self,
        snapshot: RepoSnapshot,
        classification: ProjectClassification,
        memory: RepositoryMemory,
    ) -> tuple[MasterPromptSpec, TokenUsage]:
        """Generate structured MasterPromptSpec for a single repository."""
        existing_mp = snapshot.existing_context_files.get(".context/MASTER_PROMPT.md", "(none)")
        user_prompt = self._prompts.render(
            "synchronize_master_prompt.md",
            classification_json=classification.model_dump_json(indent=2),
            memory_json=memory.model_dump_json(indent=2),
            existing_master_prompt=existing_mp,
        )
        spec, resp = self._grok.create_structured(
            system_prompt=self._prompts.system_prompt(),
            user_prompt=user_prompt,
            schema_name="master_prompt_spec",
            json_schema=MASTER_PROMPT_SCHEMA,
            response_model=MasterPromptSpec,
            operation="synchronize_master_prompt",
            repository=snapshot.repo.full_name,
            prompt_cache_key=self._prompts.prompt_cache_key("master-prompt"),
        )
        return spec, resp.usage
