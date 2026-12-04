"""Strict path allowlisting, source/workflow protection, and sensitive file exclusion."""

from __future__ import annotations

import fnmatch
from pathlib import PurePosixPath

# Source code and operational file extensions that must NEVER be modified.
PROTECTED_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".py",
        ".pyi",
        ".js",
        ".mjs",
        ".cjs",
        ".jsx",
        ".ts",
        ".tsx",
        ".go",
        ".rs",
        ".java",
        ".kt",
        ".kts",
        ".scala",
        ".c",
        ".h",
        ".cpp",
        ".hpp",
        ".cc",
        ".cs",
        ".rb",
        ".php",
        ".swift",
        ".m",
        ".mm",
        ".sh",
        ".bash",
        ".zsh",
        ".ps1",
        ".bat",
        ".cmd",
        ".sql",
        ".tf",
        ".tfvars",
        ".hcl",
        ".yml",
        ".yaml",
        ".toml",
        ".ini",
        ".cfg",
        ".lock",
        ".gradle",
        ".xml",
        ".dockerfile",
    }
)

# Operational filenames that must NEVER be modified.
PROTECTED_FILENAMES: frozenset[str] = frozenset(
    {
        "dockerfile",
        "makefile",
        "justfile",
        "procfile",
        "package.json",
        "package-lock.json",
        "pnpm-lock.yaml",
        "yarn.lock",
        "pyproject.toml",
        "requirements.txt",
        "poetry.lock",
        "pipfile",
        "pipfile.lock",
        "cargo.toml",
        "cargo.lock",
        "go.mod",
        "go.sum",
        "gemfile",
        "gemfile.lock",
        "composer.json",
        "composer.lock",
        "pom.xml",
        "build.gradle",
        "codeowners",
        "license",
        "readme.md",
    }
)

# Protected path prefixes (case-insensitive).
PROTECTED_PREFIXES: tuple[str, ...] = (
    ".github/",
    ".gitlab/",
    ".circleci/",
    ".azure-pipelines/",
    ".git/",
    "src/",
    "app/",
    "lib/",
    "pkg/",
    "cmd/",
    "internal/",
    "infra/",
    "terraform/",
    "k8s/",
    "helm/",
    "deploy/",
)

# Sensitive file glob patterns that must NEVER be read or sent to any LLM.
SENSITIVE_PATH_PATTERNS: tuple[str, ...] = (
    ".env",
    ".env.*",
    "*.env",
    "**/.env",
    "**/.env.*",
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    "*.jks",
    "*.keystore",
    "*.crt",
    "*.der",
    "*id_rsa*",
    "*id_ed25519*",
    "*id_ecdsa*",
    "*.tfstate",
    "*.tfstate.*",
    "*.tfvars",
    "*.tfvars.*",
    "*kubeconfig*",
    ".netrc",
    ".npmrc",
    ".pypirc",
    ".docker/config.json",
    "**/service-account*.json",
    "**/firebase-adminsdk*.json",
    "*.sqlite",
    "*.sqlite3",
    "*.db",
    "*.dump",
    "*.bak",
)

SENSITIVE_KEYWORD_EXTENSIONS: frozenset[str] = frozenset(
    {
        "",
        ".json",
        ".yaml",
        ".yml",
        ".toml",
        ".ini",
        ".cfg",
        ".conf",
        ".env",
        ".txt",
        ".xml",
        ".properties",
        ".plist",
        ".csv",
    }
)

# Allowlisted harmless documentation/template filenames that may contain words like "secret"
# in their name (e.g., `.env.example` or `secrets.py` in our own scanner) — wait:
# For maximum safety, we still NEVER read `.env.*` unless explicitly `.env.example`,
# and we exclude `.key`/`.pem`/etc. unconditionally.
SAFE_EXEMPTION_EXACT_NAMES: frozenset[str] = frozenset(
    {
        ".env.example",
        ".env.sample",
        ".env.template",
    }
)


def normalize_repo_path(path: str) -> str:
    """Normalize a repository-relative POSIX path and reject traversal or absolute paths."""
    raw = path.strip().replace("\\", "/")
    if not raw:
        raise ValueError("Repository path cannot be empty")
    if raw.startswith("/") or raw.startswith("~"):
        raise ValueError(f"Absolute or home-relative path is forbidden: {path!r}")
    if "\x00" in raw:
        raise ValueError(f"Null byte in path is forbidden: {path!r}")

    parts = [part for part in raw.split("/") if part not in {"", "."}]
    if not parts:
        raise ValueError(f"Invalid repository path: {path!r}")
    if any(part == ".." for part in parts):
        raise ValueError(f"Path traversal ('..') is forbidden: {path!r}")

    return "/".join(parts)


def is_protected_source_or_workflow_path(path: str) -> bool:
    """Return True if path targets source code, workflows, or operational files."""
    try:
        normalized = normalize_repo_path(path)
    except ValueError:
        return True

    lowered = normalized.lower()
    if lowered.startswith(PROTECTED_PREFIXES):
        return True

    pure = PurePosixPath(lowered)
    if pure.name in PROTECTED_FILENAMES:
        return True

    # Context directory files (.context/MEMORY.md, .context/MASTER_PROMPT.md, .context/context.json)
    # are the ONLY permissible targets. Anything outside `.context/` is treated as protected.
    if not lowered.startswith(".context/"):
        return True

    return pure.suffix in PROTECTED_EXTENSIONS


def is_sensitive_file_path(path: str) -> bool:
    """Return True if path matches a sensitive file pattern and must never be read."""
    try:
        normalized = normalize_repo_path(path)
    except ValueError:
        return True

    lowered = normalized.lower()
    basename = PurePosixPath(lowered).name

    if basename in SAFE_EXEMPTION_EXACT_NAMES:
        return False

    # Never read binary/secret artifacts or credential files.
    for pattern in SENSITIVE_PATH_PATTERNS:
        if fnmatch.fnmatch(lowered, pattern) or fnmatch.fnmatch(basename, pattern):
            return True

    # Exclude config/data/extensionless files carrying secret or credential names.
    suffix = PurePosixPath(basename).suffix
    if suffix in SENSITIVE_KEYWORD_EXTENSIONS and ("secret" in basename or "credential" in basename):
        return True

    # Specifically protect GitHub App private keys or credentials anywhere in tree.
    return basename.endswith((".key", ".pem", ".p12", ".pfx", ".kdbx", ".gpg", ".asc"))


class PathPolicy:
    """Enforces deny-by-default path allowlisting for repository writes."""

    def __init__(self, allowed_paths: list[str]) -> None:
        normalized_paths: list[str] = []
        for entry in allowed_paths:
            norm = normalize_repo_path(entry)
            if not norm.startswith(".context/"):
                raise ValueError(f"Allowlisted write path must reside inside '.context/': {entry!r}")
            if is_protected_source_or_workflow_path(norm):
                raise ValueError(f"Allowlisted write path targets protected extension: {entry!r}")
            normalized_paths.append(norm)
        self._allowed: frozenset[str] = frozenset(normalized_paths)

    @property
    def allowed_paths(self) -> frozenset[str]:
        return self._allowed

    def is_write_allowed(self, path: str) -> bool:
        """Return True ONLY if normalized path is explicitly allowlisted and unprotected."""
        try:
            normalized = normalize_repo_path(path)
        except ValueError:
            return False

        if is_protected_source_or_workflow_path(normalized):
            return False
        if is_sensitive_file_path(normalized):
            return False
        return normalized in self._allowed

    def assert_write_allowed(self, path: str) -> str:
        """Validate path for write access and return normalized path, or raise ValueError."""
        normalized = normalize_repo_path(path)
        if not self.is_write_allowed(normalized):
            raise ValueError(
                f"Write to '{normalized}' is blocked by strict safety allowlist. "
                f"Permitted paths: {sorted(self._allowed)}"
            )
        return normalized
