"""Context engine: builds a bounded, redacted snapshot of a repository for analysis."""

from __future__ import annotations

import fnmatch
import hashlib
import math
import posixpath
from dataclasses import dataclass, field

from gcm.config import ContextConfig
from gcm.discovery import Repository
from gcm.errors import ConflictError, NotFoundError
from gcm.github.client import GitHubClient
from gcm.llm.usage import estimate_tokens
from gcm.safety import SafetyEngine

SKIP_DIRS = {
    ".git", "node_modules", "bower_components", "vendor", "dist", "build", "out", "target", "bin", "obj",
    ".venv", "venv", "env", "__pycache__", ".mypy_cache", ".pytest_cache", ".ruff_cache", ".tox", ".next",
    ".nuxt", ".svelte-kit", ".angular", "coverage", "htmlcov", ".idea", ".vscode", "site-packages", "Pods",
    ".gradle", "_site", ".cache", ".terraform", ".parcel-cache", ".turbo", ".yarn", "jspm_packages",
}

BINARY_EXTENSIONS = {
    "png", "jpg", "jpeg", "gif", "bmp", "ico", "svg", "webp", "avif", "tif", "tiff", "psd", "ai", "sketch", "fig",
    "pdf", "zip", "gz", "tgz", "bz2", "xz", "tar", "rar", "7z", "jar", "war", "ear", "class", "exe", "dll", "so",
    "dylib", "o", "a", "lib", "pyc", "pyo", "whl", "egg", "woff", "woff2", "ttf", "eot", "otf", "mp3", "mp4",
    "m4a", "mov", "avi", "mkv", "webm", "wav", "flac", "ogg", "xlsx", "xls", "docx", "doc", "pptx", "ppt", "odt",
    "bin", "dat", "iso", "dmg", "img", "parquet", "feather", "h5", "hdf5", "pkl", "pickle", "npy", "npz", "onnx",
    "pt", "pth", "ckpt", "safetensors", "sqlite", "sqlite3", "db", "mdb", "accdb", "mdf", "ldf", "bak", "swp",
}

LOCK_FILES = {
    "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "poetry.lock", "pipfile.lock", "composer.lock",
    "gemfile.lock", "cargo.lock", "go.sum", "uv.lock", "bun.lockb", "packages.lock.json", "pdm.lock",
}

INSTRUCTION_FILES = {"agents.md", "claude.md", ".cursorrules", "copilot-instructions.md", "contributing.md"}

MANIFEST_FILES = {
    "package.json", "pyproject.toml", "setup.py", "setup.cfg", "requirements.txt", "requirements-dev.txt",
    "pipfile", "environment.yml", "go.mod", "cargo.toml", "pom.xml", "build.gradle", "build.gradle.kts",
    "composer.json", "gemfile", "mix.exs", "pubspec.yaml", "deno.json", "tsconfig.json", "angular.json",
    "vite.config.js", "vite.config.ts", "next.config.js", "next.config.mjs", "nuxt.config.ts", "dockerfile",
    "docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml", "makefile", "procfile",
    "_config.yml", "config.toml", "hugo.toml", "mkdocs.yml", "netlify.toml", "vercel.json", "cname",
    "manage.py", "ansible.cfg", "main.tf", "chart.yaml", "serverless.yml", "app.yaml", "template.yaml",
}

ENTRY_POINT_PATTERNS = [
    "main.*", "app.*", "index.*", "server.*", "cli.*", "run.*", "__main__.py", "wsgi.py", "asgi.py",
    "src/main.*", "src/index.*", "src/app.*", "cmd/*/main.go", "program.cs", "startup.cs",
]

SOURCE_EXTENSIONS = {
    "py", "js", "mjs", "cjs", "ts", "tsx", "jsx", "vue", "svelte", "go", "rs", "java", "kt", "kts", "scala",
    "cs", "fs", "vb", "php", "rb", "ex", "exs", "swift", "m", "c", "h", "cc", "cpp", "hpp", "sh", "bash", "ps1",
    "sql", "r", "jl", "lua", "dart", "html", "htm", "css", "scss", "sass", "less", "yml", "yaml", "toml",
    "ini", "cfg", "json", "xml", "md", "rst", "txt", "ipynb", "tf", "hcl", "graphql", "proto", "dockerfile",
}

OPEN_TAG = "<repository_file"
CLOSE_TAG = "</repository_file>"


@dataclass
class TreeEntry:
    path: str
    sha: str
    size: int


@dataclass
class FileContent:
    path: str
    content: str
    truncated: bool
    tokens: int
    redactions: int = 0


@dataclass
class CommitInfo:
    sha: str
    date: str
    author: str
    message: str


@dataclass
class RepoTree:
    head_sha: str
    tree_sha: str
    entries: list[TreeEntry]
    truncated: bool

    def by_path(self) -> dict[str, TreeEntry]:
        return {e.path: e for e in self.entries}


@dataclass
class RepoSnapshot:
    repo: Repository
    tree: RepoTree
    tree_listing: str
    tree_listing_truncated: bool
    languages: dict[str, int]
    files: list[FileContent]
    commits: list[CommitInfo]
    skipped_sensitive: list[str] = field(default_factory=list)
    redactions: int = 0

    @property
    def estimated_tokens(self) -> int:
        return (estimate_tokens(self.tree_listing) + sum(f.tokens for f in self.files)
                + sum(estimate_tokens(c.message) + 12 for c in self.commits))

    @property
    def paths(self) -> list[str]:
        return [e.path for e in self.tree.entries]


def extension(path: str) -> str:
    base = posixpath.basename(path).lower()
    if base == "dockerfile" or base.startswith("dockerfile."):
        return "dockerfile"
    return base.rsplit(".", 1)[-1] if "." in base else ""


def is_ignored_path(path: str) -> bool:
    parts = path.split("/")
    if any(part in SKIP_DIRS for part in parts[:-1]):
        return True
    base = parts[-1].lower()
    if base in LOCK_FILES or base.endswith((".min.js", ".min.css", ".map", ".bundle.js", ".chunk.js")):
        return True
    return extension(path) in BINARY_EXTENSIONS


def compute_fingerprint(entries: list[TreeEntry], excluded: set[str]) -> str:
    digest = hashlib.sha256()
    for entry in sorted(entries, key=lambda e: e.path):
        if entry.path in excluded:
            continue
        digest.update(f"{entry.path}\0{entry.sha}\n".encode())
    return digest.hexdigest()


def escape_file_content(text: str) -> str:
    """Prevent repository content from closing or forging the prompt's file delimiters."""
    return text.replace(CLOSE_TAG, "</repository_file\u200b>").replace(OPEN_TAG, "<repository_file\u200b")


def file_priority(path: str) -> tuple[int, int, str] | None:
    """Lower tuples are read first. None means the file is never read."""
    lower = path.lower()
    base = posixpath.basename(lower)
    depth = lower.count("/")
    if base.startswith("readme") and depth == 0:
        return (0, depth, lower)
    if base in INSTRUCTION_FILES and depth <= 2:
        return (1, depth, lower)
    if base in MANIFEST_FILES and depth <= 2:
        return (2, depth, lower)
    if lower.startswith(".github/workflows/") and base.endswith((".yml", ".yaml")):
        return (4, depth, lower)
    if any(fnmatch.fnmatchcase(lower, p) for p in ENTRY_POINT_PATTERNS):
        return (3, depth, lower)
    if base.startswith("readme") or (lower.startswith("docs/") and base.endswith(".md") and depth <= 2):
        return (5, depth, lower)
    if extension(lower) in SOURCE_EXTENSIONS:
        return (6 + min(depth, 4), depth, lower)
    return None


class ContextEngine:
    def __init__(self, client: GitHubClient, config: ContextConfig, safety: SafetyEngine):
        self.client = client
        self.config = config
        self.safety = safety

    def load_tree(self, repo: Repository) -> RepoTree:
        base = f"/repos/{repo.owner}/{repo.name}"
        try:
            ref = self.client.get(f"{base}/git/ref/heads/{repo.default_branch}")
        except (NotFoundError, ConflictError) as exc:
            raise ConflictError(f"{repo.full_name} has no commits on {repo.default_branch}") from exc
        head_sha = ref["object"]["sha"]
        commit = self.client.get(f"{base}/git/commits/{head_sha}")
        tree_sha = commit["tree"]["sha"]
        tree = self.client.get(f"{base}/git/trees/{tree_sha}", params={"recursive": "1"})
        entries = [
            TreeEntry(item["path"], item["sha"], int(item.get("size") or 0))
            for item in tree.get("tree", [])
            if item.get("type") == "blob"
        ]
        return RepoTree(head_sha, tree_sha, entries, bool(tree.get("truncated")))

    def read_text(self, repo: Repository, entry: TreeEntry) -> str | None:
        raw = self.client.get_blob_bytes(repo.owner, repo.name, entry.sha)
        if b"\x00" in raw[:8192]:
            return None
        return raw.decode("utf-8", errors="replace")

    def _tree_listing(self, entries: list[TreeEntry], budget_tokens: int) -> tuple[str, bool]:
        visible = [e for e in entries if not is_ignored_path(e.path)]
        hidden = len(entries) - len(visible)
        visible.sort(key=lambda e: (e.path.count("/"), e.path))
        lines: list[str] = []
        used = 0
        truncated = False
        for entry in visible[: self.config.max_tree_entries]:
            line = f"{entry.path} ({entry.size} B)"
            cost = estimate_tokens(line) + 1
            if used + cost > budget_tokens:
                truncated = True
                break
            lines.append(line)
            used += cost
        if len(visible) > len(lines):
            truncated = True
            dirs: dict[str, int] = {}
            for entry in visible[len(lines):]:
                top = entry.path.split("/", 1)[0] if "/" in entry.path else "."
                dirs[top] = dirs.get(top, 0) + 1
            summary = ", ".join(f"{d}/: {n}" for d, n in sorted(dirs.items(), key=lambda kv: -kv[1])[:20])
            lines.append(f"... {len(visible) - len(lines)} more files not listed ({summary})")
        if hidden:
            lines.append(f"... {hidden} dependency, build, binary, or lock files omitted")
        return "\n".join(lines), truncated

    def recent_commits(self, repo: Repository) -> list[CommitInfo]:
        if self.config.recent_commits <= 0:
            return []
        commits = []
        items = self.client.paginate(
            f"/repos/{repo.owner}/{repo.name}/commits",
            params={"sha": repo.default_branch, "per_page": min(self.config.recent_commits, 100)},
            limit=self.config.recent_commits,
        )
        for item in items:
            commit = item.get("commit") or {}
            message = (commit.get("message") or "").strip().splitlines()
            author = (item.get("author") or {}).get("login") or (commit.get("author") or {}).get("name") or "unknown"
            commits.append(CommitInfo(
                sha=item.get("sha", "")[:12],
                date=((commit.get("committer") or {}).get("date") or "")[:10],
                author=author,
                message=self.safety.redact(message[0][:200] if message else "")[0],
            ))
        return commits

    def build(self, repo: Repository, tree: RepoTree, *, exclude_paths: set[str]) -> RepoSnapshot:
        budget = self.config.max_context_tokens
        listing, listing_truncated = self._tree_listing(tree.entries, budget // 4)
        commits = self.recent_commits(repo)
        languages = self.client.get(f"/repos/{repo.owner}/{repo.name}/languages") or {}

        remaining = budget - estimate_tokens(listing) - sum(estimate_tokens(c.message) + 12 for c in commits)
        skipped_sensitive: list[str] = []
        candidates: list[tuple[tuple[int, int, str], TreeEntry]] = []
        for entry in tree.entries:
            if entry.path in exclude_paths or is_ignored_path(entry.path):
                continue
            if self.safety.is_sensitive_path(entry.path):
                skipped_sensitive.append(entry.path)
                continue
            if entry.size == 0 or entry.size > self.config.max_file_bytes:
                continue
            priority = file_priority(entry.path)
            if priority is not None:
                candidates.append((priority, entry))
        candidates.sort(key=lambda c: c[0])

        files: list[FileContent] = []
        total_redactions = 0
        per_file_chars = self.config.max_file_tokens * 4
        for priority, entry in candidates:
            if remaining < 200:
                break
            estimated = min(math.ceil(entry.size / 4), self.config.max_file_tokens)
            # Core files (README, instructions, manifests, entry points) are truncated to fit;
            # lower-priority files are skipped when they do not fit whole.
            if estimated > remaining and priority[0] >= 5:
                continue
            text = self.read_text(repo, entry)
            if text is None:
                continue
            text, findings = self.safety.redact(text)
            limit = min(per_file_chars, remaining * 4)
            truncated = len(text) > limit
            if truncated:
                text = text[:limit]
            tokens = estimate_tokens(text) + 20
            files.append(FileContent(entry.path, escape_file_content(text), truncated, tokens, len(findings)))
            total_redactions += len(findings)
            remaining -= tokens

        return RepoSnapshot(
            repo=repo,
            tree=tree,
            tree_listing=listing,
            tree_listing_truncated=listing_truncated or tree.truncated,
            languages=languages,
            files=files,
            commits=commits,
            skipped_sensitive=skipped_sensitive,
            redactions=total_redactions,
        )
