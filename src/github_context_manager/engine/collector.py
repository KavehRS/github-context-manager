"""Safe read-only repository snapshot collection (remote via GitHub API and local filesystem)."""

from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path, PurePosixPath

from github_context_manager.config import SafetyConfig
from github_context_manager.github.client import GitHubClient
from github_context_manager.models import CollectedFile, RepositoryInfo, RepoSnapshot
from github_context_manager.safety.injection import detect_prompt_injection, wrap_untrusted_content
from github_context_manager.safety.policy import is_sensitive_file_path
from github_context_manager.safety.secrets import redact_secrets

# High-value files prioritized when selecting a bounded snapshot of a repository.
PRIORITY_EXACT_NAMES: tuple[str, ...] = (
    "readme.md",
    "readme.rst",
    "readme.txt",
    "pyproject.toml",
    "package.json",
    "cargo.toml",
    "go.mod",
    "pom.xml",
    "build.gradle",
    "build.gradle.kts",
    "gemfile",
    "composer.json",
    "requirements.txt",
    "dockerfile",
    "docker-compose.yml",
    "docker-compose.yaml",
    "makefile",
    "justfile",
    "architecture.md",
    "contributing.md",
    "agents.md",
    "claude.md",
)

IGNORED_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "node_modules",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        "dist",
        "build",
        "target",
        ".next",
        ".nuxt",
        "vendor",
        "coverage",
        "htmlcov",
        "audit-reports",
    }
)

BINARY_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".webp",
        ".ico",
        ".svg",
        ".pdf",
        ".zip",
        ".tar",
        ".gz",
        ".bz2",
        ".xz",
        ".7z",
        ".woff",
        ".woff2",
        ".ttf",
        ".eot",
        ".mp3",
        ".mp4",
        ".mov",
        ".avi",
        ".pyc",
        ".pyo",
        ".so",
        ".dll",
        ".dylib",
        ".exe",
        ".bin",
        ".wasm",
    }
)


def _is_ignored_tree_path(path: str) -> bool:
    parts = PurePosixPath(path).parts
    if any(part in IGNORED_DIRS for part in parts):
        return True
    suffix = PurePosixPath(path.lower()).suffix
    return suffix in BINARY_EXTENSIONS


def _priority_score(path: str) -> tuple[int, int, str]:
    lowered = path.lower()
    pure = PurePosixPath(lowered)
    depth = len(pure.parts)

    if pure.name in PRIORITY_EXACT_NAMES:
        return (0, depth, path)
    if lowered.startswith("docs/") and pure.suffix in {".md", ".rst", ".txt"}:
        return (1, depth, path)
    if lowered.startswith("config/") and pure.suffix in {".yaml", ".yml", ".toml", ".json"}:
        return (2, depth, path)
    if lowered.startswith(".github/workflows/"):
        return (3, depth, path)
    if pure.suffix in {".py", ".ts", ".tsx", ".js", ".go", ".rs", ".java", ".rb", ".cs"}:
        return (4, depth, path)
    return (5, depth, path)


def _compute_source_fingerprint(tree_paths: list[str], collected: list[CollectedFile]) -> str:
    """Compute a deterministic SHA-256 fingerprint excluding `.context/` files."""
    hasher = hashlib.sha256()
    for path in sorted(p for p in tree_paths if not p.startswith(".context/")):
        hasher.update(path.encode("utf-8"))
        hasher.update(b"\n")
    for item in sorted(collected, key=lambda f: f.path):
        if item.path.startswith(".context/"):
            continue
        hasher.update(item.path.encode("utf-8"))
        hasher.update(b":")
        hasher.update(hashlib.sha256(item.content.encode("utf-8")).digest())
        hasher.update(b"\n")
    return hasher.hexdigest()


def format_snapshot_for_prompt(snapshot: RepoSnapshot) -> str:
    """Render a RepoSnapshot into a prompt-safe, injection-bounded text block."""
    tree_preview = snapshot.tree_paths[:200]
    tree_extra = len(snapshot.tree_paths) - len(tree_preview)
    lines: list[str] = [
        f"Repository: {snapshot.repo.full_name}",
        f"Default Branch: {snapshot.default_branch}",
        f"HEAD SHA: {snapshot.head_sha}",
        f"Primary Reported Language: {snapshot.repo.language or 'unknown'}",
        f"Description: {snapshot.repo.description or 'none'}",
        f"Topics: {', '.join(snapshot.repo.topics) if snapshot.repo.topics else 'none'}",
        f"Source Fingerprint: {snapshot.source_fingerprint}",
        "",
        "Repository File Tree:",
        *[f"- {p}" for p in tree_preview],
    ]
    if tree_extra > 0:
        lines.append(f"... ({tree_extra} additional files omitted)")

    lines.append("")
    lines.append("Collected File Excerpts:")
    for item in snapshot.collected_files:
        lines.append(wrap_untrusted_content(item.content, item.path))
    return "\n".join(lines)


class RepositoryCollector:
    """Collects bounded, redacted, injection-checked snapshots via the GitHub REST API."""

    def __init__(self, github_client: GitHubClient, safety_config: SafetyConfig) -> None:
        self._github = github_client
        self._safety = safety_config

    def collect(self, repo: RepositoryInfo) -> RepoSnapshot:
        """Build a read-only RepoSnapshot for an authorized GitHub repository."""
        branch = repo.policy.branch or repo.default_branch
        head_sha = self._github.get_branch_head_sha(
            repo.owner,
            repo.name,
            branch,
            installation_id=repo.installation_id,
        )
        all_paths = self._github.get_tree_paths(
            repo.owner,
            repo.name,
            head_sha,
            installation_id=repo.installation_id,
        )

        visible_paths: list[str] = []
        excluded_sensitive: list[str] = []
        for path in all_paths:
            if is_sensitive_file_path(path):
                excluded_sensitive.append(path)
                continue
            if _is_ignored_tree_path(path):
                continue
            visible_paths.append(path)

        # Fetch existing context files first (always inside `.context/`).
        existing_context: dict[str, str] = {}
        allowed_set = set(repo.policy.allowed_paths or self._safety.allowed_paths)
        for ctx_path in sorted(allowed_set):
            if ctx_path in all_paths:
                content = self._github.get_file_content(
                    repo.owner,
                    repo.name,
                    ctx_path,
                    head_sha,
                    installation_id=repo.installation_id,
                )
                if content is not None:
                    existing_context[ctx_path] = content

        # Select top candidate source/doc files excluding `.context/`.
        candidates = sorted(
            [p for p in visible_paths if not p.startswith(".context/")],
            key=_priority_score,
        )

        collected: list[CollectedFile] = []
        injection_warnings: list[str] = []
        total_bytes = 0

        for path in candidates:
            if len(collected) >= self._safety.max_collected_files:
                break
            if total_bytes >= self._safety.max_total_collected_bytes:
                break

            raw_content = self._github.get_file_content(
                repo.owner,
                repo.name,
                path,
                head_sha,
                installation_id=repo.installation_id,
            )
            if raw_content is None:
                continue

            truncated = False
            content = raw_content
            raw_bytes = len(content.encode("utf-8"))
            if raw_bytes > self._safety.max_bytes_per_collected_file:
                content = content.encode("utf-8")[: self._safety.max_bytes_per_collected_file].decode(
                    "utf-8", errors="ignore"
                )
                content += "\n... [TRUNCATED]"
                truncated = True

            redactions = 0
            if self._safety.enforce_secret_scanning:
                content, redactions = redact_secrets(content)

            signals: list[str] = []
            if self._safety.enforce_prompt_injection_guards:
                signals = detect_prompt_injection(content)
                for sig in signals:
                    injection_warnings.append(f"Prompt injection signal '{sig}' in '{path}'")

            encoded_len = len(content.encode("utf-8"))
            if total_bytes + encoded_len > self._safety.max_total_collected_bytes:
                continue

            total_bytes += encoded_len
            collected.append(
                CollectedFile(
                    path=path,
                    content=content,
                    size_bytes=encoded_len,
                    truncated=truncated,
                    redactions_applied=redactions,
                    injection_signals=signals,
                )
            )

        fingerprint = _compute_source_fingerprint(visible_paths, collected)
        return RepoSnapshot(
            repo=repo,
            head_sha=head_sha,
            default_branch=branch,
            tree_paths=visible_paths,
            collected_files=collected,
            existing_context_files=existing_context,
            excluded_sensitive_paths=sorted(excluded_sensitive),
            injection_warnings=injection_warnings,
            source_fingerprint=fingerprint,
        )


class LocalRepoCollector:
    """Collects a read-only RepoSnapshot from a local git repository (for local/offline audit)."""

    def __init__(self, safety_config: SafetyConfig) -> None:
        self._safety = safety_config

    @staticmethod
    def _git(repo_dir: Path, *args: str) -> str:
        try:
            proc = subprocess.run(  # noqa: S603
                ["git", *args],  # noqa: S607
                cwd=repo_dir,
                check=True,
                capture_output=True,
                text=True,
            )
            return proc.stdout.strip()
        except Exception:  # noqa: BLE001
            return ""

    def collect(self, repo_dir: Path | str, full_name: str | None = None) -> RepoSnapshot:
        """Build a read-only RepoSnapshot directly from a local git working directory."""
        root = Path(repo_dir).resolve()
        branch = self._git(root, "rev-parse", "--abbrev-ref", "HEAD") or "main"
        head_sha = self._git(root, "rev-parse", "HEAD") or "0" * 40

        resolved_name = full_name or f"local/{root.name}"
        owner, name = resolved_name.split("/", 1) if "/" in resolved_name else ("local", root.name)
        repo_info = RepositoryInfo(
            owner=owner,
            name=name,
            full_name=f"{owner}/{name}",
            default_branch=branch,
        )

        visible_paths: list[str] = []
        excluded_sensitive: list[str] = []

        for file_path in sorted(root.rglob("*")):
            if not file_path.is_file():
                continue
            rel = file_path.relative_to(root).as_posix()
            if _is_ignored_tree_path(rel):
                continue
            if is_sensitive_file_path(rel):
                excluded_sensitive.append(rel)
                continue
            visible_paths.append(rel)

        existing_context: dict[str, str] = {}
        for ctx_path in sorted(self._safety.allowed_paths):
            full_ctx = root / ctx_path
            if full_ctx.is_file():
                existing_context[ctx_path] = full_ctx.read_text(encoding="utf-8", errors="replace")

        candidates = sorted(
            [p for p in visible_paths if not p.startswith(".context/")],
            key=_priority_score,
        )

        collected: list[CollectedFile] = []
        injection_warnings: list[str] = []
        total_bytes = 0

        for rel in candidates:
            if len(collected) >= self._safety.max_collected_files:
                break
            if total_bytes >= self._safety.max_total_collected_bytes:
                break

            raw_bytes = (root / rel).read_bytes()
            if b"\x00" in raw_bytes:
                continue

            truncated = False
            if len(raw_bytes) > self._safety.max_bytes_per_collected_file:
                raw_bytes = raw_bytes[: self._safety.max_bytes_per_collected_file]
                truncated = True

            content = raw_bytes.decode("utf-8", errors="replace")
            if truncated:
                content += "\n... [TRUNCATED]"

            redactions = 0
            if self._safety.enforce_secret_scanning:
                content, redactions = redact_secrets(content)

            signals: list[str] = []
            if self._safety.enforce_prompt_injection_guards:
                signals = detect_prompt_injection(content)
                for sig in signals:
                    injection_warnings.append(f"Prompt injection signal '{sig}' in '{rel}'")

            encoded_len = len(content.encode("utf-8"))
            if total_bytes + encoded_len > self._safety.max_total_collected_bytes:
                continue

            total_bytes += encoded_len
            collected.append(
                CollectedFile(
                    path=rel,
                    content=content,
                    size_bytes=encoded_len,
                    truncated=truncated,
                    redactions_applied=redactions,
                    injection_signals=signals,
                )
            )

        fingerprint = _compute_source_fingerprint(visible_paths, collected)
        return RepoSnapshot(
            repo=repo_info,
            head_sha=head_sha,
            default_branch=branch,
            tree_paths=visible_paths,
            collected_files=collected,
            existing_context_files=existing_context,
            excluded_sensitive_paths=sorted(excluded_sensitive),
            injection_warnings=injection_warnings,
            source_fingerprint=fingerprint,
        )
