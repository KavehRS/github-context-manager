"""Project classification using deterministic heuristics and Grok structured analysis."""

from __future__ import annotations

from collections import Counter
from pathlib import PurePosixPath

from github_context_manager.engine.collector import format_snapshot_for_prompt
from github_context_manager.grok.client import GrokClient
from github_context_manager.grok.schemas import PROJECT_CLASSIFICATION_SCHEMA
from github_context_manager.models import ProjectClassification, RepoSnapshot, TokenUsage
from github_context_manager.prompts.loader import PromptLoader

EXTENSION_LANGUAGE_MAP: dict[str, str] = {
    ".py": "Python",
    ".ts": "TypeScript",
    ".tsx": "TypeScript",
    ".js": "JavaScript",
    ".jsx": "JavaScript",
    ".go": "Go",
    ".rs": "Rust",
    ".java": "Java",
    ".kt": "Kotlin",
    ".rb": "Ruby",
    ".php": "PHP",
    ".cs": "C#",
    ".cpp": "C++",
    ".c": "C",
    ".swift": "Swift",
    ".tf": "HCL",
    ".sh": "Shell",
}


def heuristic_classify(snapshot: RepoSnapshot) -> ProjectClassification:
    """Deterministic local classification requiring no external API credentials."""
    lang_counts: Counter[str] = Counter()
    lower_paths = [p.lower() for p in snapshot.tree_paths]
    lower_set = set(lower_paths)

    for path in snapshot.tree_paths:
        ext = PurePosixPath(path.lower()).suffix
        if ext in EXTENSION_LANGUAGE_MAP:
            lang_counts[EXTENSION_LANGUAGE_MAP[ext]] += 1

    languages = [lang for lang, _ in lang_counts.most_common()]
    primary_language = languages[0] if languages else (snapshot.repo.language or "unknown")

    manifest_names = {
        "pyproject.toml",
        "requirements.txt",
        "package.json",
        "cargo.toml",
        "go.mod",
        "gemfile",
        "composer.json",
        "pom.xml",
    }
    manifest_content = "\n".join(
        f.content.lower()
        for f in snapshot.collected_files
        if PurePosixPath(f.path.lower()).name in manifest_names
    )

    frameworks: list[str] = []
    manifest_signals = [
        ("Pydantic", "pydantic"),
        ("FastAPI", "fastapi"),
        ("Django", "django"),
        ("Flask", "flask"),
        ("httpx", "httpx"),
        ("PyJWT", "pyjwt"),
        ("pytest", "pytest"),
        ("React", '"react"'),
        ("Next.js", '"next"'),
        ("Express", '"express"'),
    ]
    for label, signal in manifest_signals:
        if signal in manifest_content:
            frameworks.append(label)

    if any(p.endswith(".tf") for p in lower_paths):
        frameworks.append("Terraform")
    if any(PurePosixPath(p).name == "dockerfile" or p.endswith(".dockerfile") for p in lower_paths):
        frameworks.append("Docker")
    if any(p.startswith(".github/workflows/") for p in lower_paths):
        frameworks.append("GitHub Actions")

    # Infer project type from structure & manifests.
    has_workflows = any(p.startswith(".github/workflows/") for p in lower_paths)
    has_tests = any(p.startswith("tests/") or "test_" in p or ".test." in p for p in lower_paths)
    has_docs = any(p.startswith("docs/") or p == "readme.md" for p in lower_paths)

    if any(p.endswith(".tf") for p in lower_paths):
        project_type = "infrastructure"
        arch_style = "infrastructure-as-code"
    elif "pyproject.toml" in lower_set and any("cli.py" in p for p in lower_paths):
        project_type = "automation" if has_workflows else "cli-tool"
        arch_style = "modular-python-package"
    elif "package.json" in lower_set and any(f in frameworks for f in ("React", "Next.js")):
        project_type = "web-application"
        arch_style = "frontend-web-app"
    elif "pyproject.toml" in lower_set or "cargo.toml" in lower_set or "go.mod" in lower_set:
        project_type = "library"
        arch_style = "modular-package"
    elif not languages and has_docs:
        project_type = "documentation"
        arch_style = "documentation-repository"
    else:
        project_type = "unknown"
        arch_style = "standard-repository"

    entrypoints = [
        p
        for p in snapshot.tree_paths
        if PurePosixPath(p.lower()).name
        in {"cli.py", "__main__.py", "main.py", "app.py", "index.ts", "index.js", "main.go", "main.rs"}
    ][:8]

    risk_flags: list[str] = []
    if not has_tests and languages:
        risk_flags.append("No automated test suite detected in repository tree.")
    if "readme.md" not in lower_set:
        risk_flags.append("Repository is missing a root README.md.")
    if snapshot.injection_warnings:
        risk_flags.append(
            f"Detected {len(snapshot.injection_warnings)} prompt-injection pattern(s) in repository files."
        )
    if snapshot.excluded_sensitive_paths:
        risk_flags.append(
            f"Excluded {len(snapshot.excluded_sensitive_paths)} sensitive file path(s) from collection."
        )

    maturity = "active" if (has_tests and has_docs) else "prototype"
    if not snapshot.tree_paths:
        maturity = "unknown"

    summary = (
        f"{snapshot.repo.full_name} is a {primary_language} {project_type} repository "
        f"({len(snapshot.tree_paths)} tracked non-binary files inspected)."
    )

    return ProjectClassification(
        project_type=project_type,
        primary_language=primary_language,
        languages=languages,
        frameworks=frameworks,
        architecture_style=arch_style,
        maturity=maturity,
        confidence=0.72 if languages else 0.4,
        key_entrypoints=entrypoints,
        risk_flags=risk_flags,
        summary=summary,
    )


class ProjectClassifier:
    """Classifies repositories with Grok structured outputs and deterministic fallback context."""

    def __init__(self, grok_client: GrokClient, prompt_loader: PromptLoader) -> None:
        self._grok = grok_client
        self._prompts = prompt_loader

    def classify(self, snapshot: RepoSnapshot) -> tuple[ProjectClassification, TokenUsage]:
        """Classify a repository using xAI Responses API structured output."""
        user_prompt = self._prompts.render(
            "classify_project.md",
            repository_snapshot=format_snapshot_for_prompt(snapshot),
        )
        classification, resp = self._grok.create_structured(
            system_prompt=self._prompts.system_prompt(),
            user_prompt=user_prompt,
            schema_name="project_classification",
            json_schema=PROJECT_CLASSIFICATION_SCHEMA,
            response_model=ProjectClassification,
            operation="classify_project",
            repository=snapshot.repo.full_name,
            prompt_cache_key=self._prompts.prompt_cache_key("classify"),
        )
        return classification, resp.usage
