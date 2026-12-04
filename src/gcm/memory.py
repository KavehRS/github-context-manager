"""Repository memory: output schema, Grok and heuristic generation, validation, and rendering."""

from __future__ import annotations

import json
import posixpath
import re
from dataclasses import dataclass
from typing import Any

from jsonschema import Draft202012Validator

from gcm import MANAGED_BY, MEMORY_SCHEMA_VERSION, __version__
from gcm.audit import utcnow_iso
from gcm.classifier import CATEGORIES, STATUSES, Classification
from gcm.config import Config
from gcm.context_engine import RepoSnapshot, file_priority
from gcm.errors import InvalidModelOutputError
from gcm.llm.grok import GrokClient
from gcm.llm.usage import TokenUsage, UsageTracker, estimate_tokens
from gcm.safety import MARKDOWN_MARKER, SafetyEngine
from gcm.templating import load_template_source, render


def _str(max_length: int) -> dict:
    return {"type": "string", "maxLength": max_length}


def _str_list(max_items: int, max_length: int = 400) -> dict:
    return {"type": "array", "maxItems": max_items, "items": _str(max_length)}


def _path_list(max_items: int) -> dict:
    return {
        "type": "array",
        "maxItems": max_items,
        "items": {
            "type": "object",
            "properties": {"path": _str(300), "description": _str(400)},
            "required": ["path", "description"],
            "additionalProperties": False,
        },
    }


MEMORY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "summary": _str(700),
        "purpose": _str(1500),
        "category": {"type": "string", "enum": CATEGORIES},
        "status": {"type": "string", "enum": STATUSES},
        "audience": _str(400),
        "tech_stack": {
            "type": "object",
            "properties": {
                "languages": _str_list(12, 60),
                "frameworks": _str_list(20, 80),
                "tools": _str_list(20, 80),
            },
            "required": ["languages", "frameworks", "tools"],
            "additionalProperties": False,
        },
        "architecture": _str(4000),
        "key_components": _path_list(25),
        "entry_points": _path_list(12),
        "setup_and_usage": _str_list(15),
        "configuration": _str_list(15),
        "conventions": _str_list(15),
        "external_integrations": _str_list(15),
        "risks_and_gaps": _str_list(15),
        "open_questions": _str_list(10),
        "agent_guidance": _str_list(15),
    },
    "required": [
        "summary", "purpose", "category", "status", "audience", "tech_stack", "architecture", "key_components",
        "entry_points", "setup_and_usage", "configuration", "conventions", "external_integrations",
        "risks_and_gaps", "open_questions", "agent_guidance",
    ],
    "additionalProperties": False,
}

_VALIDATOR = Draft202012Validator(MEMORY_SCHEMA)
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def validate_memory(data: dict) -> list[str]:
    return [f"{'/'.join(map(str, e.absolute_path)) or '<root>'}: {e.message}" for e in _VALIDATOR.iter_errors(data)]


def sanitize_text(value: str) -> str:
    """Strip control characters and HTML comment delimiters so output cannot forge managed markers."""
    value = _CONTROL.sub("", value)
    return value.replace("<!--", "<! --").replace("-->", "-- >").strip()


def sanitize_memory(data: Any) -> Any:
    if isinstance(data, str):
        return sanitize_text(data)
    if isinstance(data, list):
        return [sanitize_memory(v) for v in data]
    if isinstance(data, dict):
        return {k: sanitize_memory(v) for k, v in data.items()}
    return data


def ground_paths(memory: dict, known_paths: set[str]) -> list[str]:
    """Drop component/entry-point references to paths that do not exist in the repository."""
    known_dirs = {posixpath.dirname(p) for p in known_paths}
    expanded = set(known_dirs)
    for d in known_dirs:
        while d:
            d = posixpath.dirname(d)
            expanded.add(d)
    dropped = []
    for key in ("key_components", "entry_points"):
        kept = []
        for item in memory.get(key, []):
            path = item["path"].strip().strip("`").lstrip("./").rstrip("/")
            if path in known_paths or path in expanded or path == "":
                item["path"] = path or "."
                kept.append(item)
            else:
                dropped.append(item["path"])
        memory[key] = kept
    return dropped


@dataclass
class GeneratedMemory:
    memory: dict
    mode: str  # "grok" or "heuristic"
    model: str | None
    usage: TokenUsage
    cost_usd: float
    dropped_paths: list[str]
    attempts: int


class MemoryGenerator:
    def __init__(self, config: Config, safety: SafetyEngine, tracker: UsageTracker, grok: GrokClient | None):
        self.config = config
        self.safety = safety
        self.tracker = tracker
        self.grok = grok
        self.system_prompt = load_template_source(config.resolve(config.memory.system_prompt))
        self.request_template = load_template_source(config.resolve(config.memory.request_template))

    def build_request(self, snapshot: RepoSnapshot, classification: Classification) -> str:
        repo = snapshot.repo
        return render(
            self.request_template,
            repo=repo,
            classification=classification,
            snapshot=snapshot,
            categories=CATEGORIES,
            statuses=STATUSES,
        )

    def generate(self, snapshot: RepoSnapshot, classification: Classification, *, offline: bool) -> GeneratedMemory:
        if offline or self.grok is None:
            return self.heuristic(snapshot, classification)
        repo = snapshot.repo.full_name
        model = self.grok.model
        request = self.build_request(snapshot, classification)
        max_output = self.config.grok.max_output_tokens
        estimated_input = estimate_tokens(self.system_prompt) + estimate_tokens(request)
        usage_total = TokenUsage()
        cost_total = 0.0
        last_error = ""
        for attempt in (1, 2):
            self.tracker.check(repo, model, estimated_input, max_output)
            prompt = request if attempt == 1 else (
                request + "\n\nYour previous answer was rejected: " + last_error[:500]
                + "\nReturn a corrected JSON object that satisfies the schema exactly."
            )
            try:
                result = self.grok.generate_json(
                    system=self.system_prompt, user=prompt, schema=MEMORY_SCHEMA, schema_name="repository_memory",
                    max_output_tokens=max_output, temperature=self.config.grok.temperature,
                )
            except InvalidModelOutputError as exc:
                usage = getattr(exc, "usage", TokenUsage())
                cost_total += self.tracker.record(repo, model, f"memory_attempt_{attempt}", usage).cost_usd
                usage_total = usage_total + usage
                last_error = str(exc)
                continue
            record = self.tracker.record(repo, result.model, f"memory_attempt_{attempt}", result.usage,
                                         result.response_id)
            usage_total = usage_total + result.usage
            cost_total += record.cost_usd
            errors = validate_memory(result.data)
            if errors:
                last_error = "; ".join(errors[:10])
                continue
            memory = sanitize_memory(result.data)
            memory, _ = self._redact(memory)
            dropped = ground_paths(memory, set(snapshot.paths))
            if snapshot.repo.archived:
                memory["status"] = "archived"
            return GeneratedMemory(memory, "grok", result.model, usage_total, cost_total, dropped, attempt)
        raise InvalidModelOutputError(f"Model output failed validation twice: {last_error[:300]}")

    def _redact(self, memory: dict) -> tuple[dict, int]:
        text, findings = self.safety.redact(json.dumps(memory, ensure_ascii=False))
        return json.loads(text), len(findings)

    # ----- deterministic fallback ---------------------------------------------------------------

    def heuristic(self, snapshot: RepoSnapshot, classification: Classification) -> GeneratedMemory:
        repo = snapshot.repo
        readme = next((f for f in snapshot.files if posixpath.basename(f.path).lower().startswith("readme")
                       and "/" not in f.path), None)
        readme_intro = _first_paragraph(readme.content) if readme else ""
        summary = repo.description or readme_intro or (
            f"{classification.category.replace('-', ' ').capitalize()} repository"
            + (f" written mainly in {classification.languages[0]['name']}" if classification.languages else "")
            + "."
        )
        paths = set(snapshot.paths)
        entry_points = []
        components = []
        for path in sorted(paths, key=lambda p: file_priority(p) or (99, 0, p)):
            priority = file_priority(path)
            if priority is None:
                continue
            if priority[0] == 3 and len(entry_points) < 8:
                entry_points.append({"path": path, "description": "Likely entry point (by file name)."})
            elif priority[0] in (1, 2) and len(components) < 15:
                components.append({"path": path, "description": _describe_known_file(path)})
        top_dirs = sorted({p.split("/", 1)[0] for p in paths if "/" in p and not p.startswith(".")})[:10]
        for d in top_dirs:
            count = sum(1 for p in paths if p.startswith(d + "/"))
            components.append({"path": d, "description": f"Directory with {count} file(s)."})

        memory = {
            "summary": sanitize_text(summary[:700]),
            "purpose": sanitize_text(readme_intro[:1500]) if readme_intro else "Not documented in the repository.",
            "category": classification.category,
            "status": classification.status,
            "audience": "Not determined (heuristic analysis).",
            "tech_stack": {
                "languages": [lang["name"] for lang in classification.languages][:12],
                "frameworks": classification.frameworks[:20],
                "tools": classification.tooling[:20],
            },
            "architecture": "Heuristic analysis only; see key components and the repository tree.",
            "key_components": components[:25],
            "entry_points": entry_points,
            "setup_and_usage": _setup_steps(paths),
            "configuration": [],
            "conventions": [],
            "external_integrations": [],
            "risks_and_gaps": _gaps(classification),
            "open_questions": [],
            "agent_guidance": [
                "This memory was generated without an LLM; verify details against the source before relying on them.",
            ],
        }
        errors = validate_memory(memory)
        if errors:
            raise InvalidModelOutputError(f"Heuristic memory failed validation: {errors[:3]}")
        return GeneratedMemory(memory, "heuristic", None, TokenUsage(), 0.0, [], 0)


def _first_paragraph(markdown: str) -> str:
    for block in re.split(r"\n\s*\n", markdown):
        text = block.strip()
        if not text or text.startswith(("#", "![", "[![", "<", "---", "```", "|")):
            continue
        return re.sub(r"\s+", " ", text)[:1500]
    return ""


KNOWN_FILES = {
    "package.json": "Node.js package manifest (dependencies and scripts).",
    "pyproject.toml": "Python project metadata and dependencies.",
    "requirements.txt": "Python dependency list.",
    "setup.py": "Python packaging script.",
    "dockerfile": "Container image definition.",
    "docker-compose.yml": "Multi-container service definition.",
    "docker-compose.yaml": "Multi-container service definition.",
    "_config.yml": "Site configuration (Jekyll).",
    "makefile": "Build and task automation.",
    "go.mod": "Go module definition.",
    "cargo.toml": "Rust crate manifest.",
    "pom.xml": "Maven build definition.",
    "composer.json": "PHP Composer manifest.",
    "gemfile": "Ruby dependency list.",
    "agents.md": "Instructions for AI coding agents.",
    "contributing.md": "Contribution guidelines.",
}


def _describe_known_file(path: str) -> str:
    return KNOWN_FILES.get(posixpath.basename(path).lower(), "Project configuration or instructions file.")


def _setup_steps(paths: set[str]) -> list[str]:
    lower = {p.lower() for p in paths}
    steps = []
    if "requirements.txt" in lower:
        steps.append("pip install -r requirements.txt")
    if "pyproject.toml" in lower:
        steps.append("pip install -e .")
    if "package.json" in lower:
        steps.append("npm install" if "yarn.lock" not in lower else "yarn install")
    if lower & {"docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml"}:
        steps.append("docker compose up")
    elif "dockerfile" in lower:
        steps.append("docker build -t <image> .")
    if "_config.yml" in lower and "gemfile" in lower:
        steps.append("bundle install && bundle exec jekyll serve")
    if "manage.py" in lower:
        steps.append("python manage.py runserver")
    if "go.mod" in lower:
        steps.append("go build ./...")
    if "cargo.toml" in lower:
        steps.append("cargo build")
    return steps


def _gaps(classification: Classification) -> list[str]:
    gaps = []
    if not classification.has_readme:
        gaps.append("No README file.")
    if not classification.has_tests:
        gaps.append("No automated tests detected.")
    if not classification.has_ci:
        gaps.append("No CI configuration detected.")
    if not classification.has_license:
        gaps.append("No license detected.")
    return gaps


# ----- state document (context.json) -------------------------------------------------------------


def build_state(*, snapshot: RepoSnapshot, fingerprint: str, classification: Classification,
                generated: GeneratedMemory, master_prompt_hash: str | None, master_prompt_target: str | None) -> dict:
    repo = snapshot.repo
    return {
        "managed_by": MANAGED_BY,
        "schema_version": MEMORY_SCHEMA_VERSION,
        "generator_version": __version__,
        "repository": repo.full_name,
        "generated_at": utcnow_iso(),
        "source": {
            "branch": repo.default_branch,
            "commit": snapshot.tree.head_sha,
            "fingerprint": fingerprint,
            "files_analyzed": len(snapshot.files),
            "files_in_tree": len(snapshot.tree.entries),
            "sensitive_files_skipped": len(snapshot.skipped_sensitive),
            "redactions": snapshot.redactions,
        },
        "generation": {
            "mode": generated.mode,
            "model": generated.model,
            "attempts": generated.attempts,
            "usage": {
                "input_tokens": generated.usage.input_tokens,
                "cached_input_tokens": generated.usage.cached_input_tokens,
                "output_tokens": generated.usage.output_tokens,
                "reasoning_tokens": generated.usage.reasoning_tokens,
            },
            "cost_usd": round(generated.cost_usd, 6),
        },
        "master_prompt": {"template_hash": master_prompt_hash, "target": master_prompt_target},
        "classification": {
            "category": generated.memory["category"],
            "heuristic_category": classification.category,
            "heuristic_confidence": classification.confidence,
            "status": generated.memory["status"],
            "signals": classification.signals,
            "languages": classification.languages,
            "has_readme": classification.has_readme,
            "has_tests": classification.has_tests,
            "has_ci": classification.has_ci,
            "has_docker": classification.has_docker,
            "has_license": classification.has_license,
        },
        "memory": generated.memory,
    }


def parse_state(text: str | None) -> dict | None:
    if not text:
        return None
    try:
        state = json.loads(text)
    except json.JSONDecodeError:
        return None
    if not isinstance(state, dict) or state.get("managed_by") != MANAGED_BY:
        return None
    if not isinstance(state.get("memory"), dict) or validate_memory(state["memory"]):
        return None
    return state


def dump_state(state: dict) -> str:
    return json.dumps(state, indent=2, ensure_ascii=False) + "\n"


def render_memory_markdown(config: Config, state: dict, repo) -> str:
    source = load_template_source(config.resolve(config.memory.render_template))
    body = render(source, state=state, memory=state["memory"], repo=repo, config=config)
    if MARKDOWN_MARKER not in body[:500]:
        body = MARKDOWN_MARKER + "\n" + body
    return body.rstrip() + "\n"
