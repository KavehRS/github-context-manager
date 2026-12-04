"""Safety engine: read protection, secret redaction, and write authorization."""

from __future__ import annotations

import fnmatch
import re
from dataclasses import dataclass

from gcm import MANAGED_BY
from gcm.config import Config
from gcm.errors import SafetyViolationError

MARKDOWN_MARKER = f"<!-- managed-by: {MANAGED_BY} -->"
BLOCK_BEGIN = f"<!-- BEGIN {MANAGED_BY} -->"
BLOCK_END = f"<!-- END {MANAGED_BY} -->"

# Files whose contents are never read, sent to the model, or written.
SENSITIVE_PATTERNS = [
    "**/.env", "**/.env.*", "**/*.env", "**/.envrc",
    "**/*.pem", "**/*.key", "**/*.p12", "**/*.pfx", "**/*.jks", "**/*.keystore",
    "**/*.kdbx", "**/*.gpg", "**/*.asc",
    "**/id_rsa*", "**/id_dsa*", "**/id_ecdsa*", "**/id_ed25519*",
    "**/.npmrc", "**/.pypirc", "**/.netrc", "**/.git-credentials", "**/.dockercfg",
    "**/.docker/config.json", "**/.aws/**", "**/.ssh/**", "**/.gnupg/**",
    "**/credentials*", "**/*credentials*.json", "**/secrets.*", "**/*secret*.json",
    "**/*secret*.y*ml", "**/service-account*.json", "**/*.tfstate", "**/*.tfstate.*",
    "**/*.tfvars", "**/terraform.tfvars.json", "**/wp-config.php", "**/local.settings.json",
    "**/appsettings.*.json", "**/*.sqlite", "**/*.sqlite3", "**/*.db", "**/*.bak", "**/*.dump",
]

# Paths the manager must never write to, regardless of other configuration.
FORBIDDEN_WRITE_PATTERNS = [
    ".git/**", ".github/**", "**/.gitmodules", ".gitattributes", ".gitignore",
    "CODEOWNERS", "docs/CODEOWNERS",
]


@dataclass(frozen=True)
class SecretPattern:
    name: str
    regex: re.Pattern[str]
    # When set, only this capture group is replaced; otherwise the full match is.
    group: int | None = None
    # High-confidence patterns block a commit when found in generated output.
    blocking: bool = True


SECRET_PATTERNS: list[SecretPattern] = [
    SecretPattern(
        "private_key",
        re.compile(
            r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----"
        ),
    ),
    SecretPattern("aws_access_key_id", re.compile(r"\b(?:AKIA|ASIA|AGPA|AIDA|AROA)[0-9A-Z]{16}\b")),
    SecretPattern("github_token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}\b")),
    SecretPattern("github_pat", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{50,}\b")),
    SecretPattern("xai_api_key", re.compile(r"\bxai-[A-Za-z0-9]{20,}\b")),
    SecretPattern("openai_api_key", re.compile(r"\bsk-(?:proj-|ant-)?[A-Za-z0-9_\-]{20,}\b")),
    SecretPattern("slack_token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b")),
    SecretPattern("slack_webhook", re.compile(r"https://hooks\.slack\.com/services/[A-Za-z0-9/]+")),
    SecretPattern("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b")),
    SecretPattern("stripe_key", re.compile(r"\b[rs]k_live_[0-9a-zA-Z]{20,}\b")),
    SecretPattern("telegram_bot_token", re.compile(r"\b\d{8,10}:AA[A-Za-z0-9_\-]{33}\b")),
    SecretPattern("jwt", re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}")),
    SecretPattern(
        "url_credentials",
        re.compile(r"\b[a-zA-Z][a-zA-Z0-9+.\-]*://[^\s:/@'\"]+:([^\s@/'\"]{3,})@"),
        group=1,
    ),
    SecretPattern(
        "assigned_secret",
        re.compile(
            r"(?i)\b(?:password|passwd|pwd|secret|api[_\-]?key|apikey|access[_\-]?token|auth[_\-]?token"
            r"|client[_\-]?secret|private[_\-]?key|connection[_\-]?string)\b[\"']?\s*[:=]\s*[\"']([^\"'\s]{6,})[\"']"
        ),
        group=1,
        blocking=False,
    ),
]

REDACTED = "[REDACTED]"


@dataclass(frozen=True)
class SecretFinding:
    pattern: str
    blocking: bool


def _glob_match(path: str, pattern: str) -> bool:
    """fnmatch with `**/` also matching zero leading directories."""
    path_l, pattern_l = path.lower(), pattern.lower()
    if fnmatch.fnmatchcase(path_l, pattern_l):
        return True
    if pattern_l.startswith("**/"):
        return fnmatch.fnmatchcase(path_l, pattern_l[3:])
    return False


def normalize_repo_path(path: str) -> str:
    if not path or "\x00" in path or "\\" in path:
        raise SafetyViolationError(f"Invalid path {path!r}", path=path, rule="invalid_path")
    if path.startswith("/") or re.match(r"^[A-Za-z]:", path):
        raise SafetyViolationError(f"Absolute paths are not allowed: {path}", path=path, rule="absolute_path")
    parts = [p for p in path.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts) or not parts:
        raise SafetyViolationError(f"Path traversal is not allowed: {path}", path=path, rule="path_traversal")
    return "/".join(parts)


class SafetyEngine:
    def __init__(self, config: Config):
        self.config = config
        self.sensitive_patterns = SENSITIVE_PATTERNS + list(config.safety.extra_sensitive_patterns)
        self.forbidden_patterns = FORBIDDEN_WRITE_PATTERNS + list(config.safety.extra_forbidden_write_patterns)

    # ----- reading -------------------------------------------------------------------------------

    def is_sensitive_path(self, path: str) -> bool:
        return any(_glob_match(path, p) for p in self.sensitive_patterns)

    @staticmethod
    def redact(text: str) -> tuple[str, list[SecretFinding]]:
        findings: list[SecretFinding] = []

        for pattern in SECRET_PATTERNS:
            def _replace(match: re.Match[str], pattern: SecretPattern = pattern) -> str:
                findings.append(SecretFinding(pattern.name, pattern.blocking))
                if pattern.group is None:
                    return REDACTED
                start, end = match.span(pattern.group)
                base = match.start()
                whole = match.group(0)
                return whole[: start - base] + REDACTED + whole[end - base:]

            text = pattern.regex.sub(_replace, text)
        return text, findings

    @staticmethod
    def scan(text: str) -> list[SecretFinding]:
        found = []
        for pattern in SECRET_PATTERNS:
            for match in pattern.regex.finditer(text):
                value = match.group(pattern.group) if pattern.group else match.group(0)
                if value != REDACTED:
                    found.append(SecretFinding(pattern.name, pattern.blocking))
        return found

    # ----- writing -------------------------------------------------------------------------------

    def managed_file_paths(self) -> set[str]:
        paths = {self.config.memory.memory_path, self.config.memory.state_path}
        if self.config.master_prompt.enabled:
            paths.add(normalize_repo_path(self.config.master_prompt.target))
        return {normalize_repo_path(p) for p in paths}

    def block_file_paths(self) -> set[str]:
        mp = self.config.master_prompt
        if mp.enabled and mp.agents_md_block:
            return {normalize_repo_path(mp.agents_md_path)}
        return set()

    def portfolio_paths(self) -> set[str]:
        directory = normalize_repo_path(self.config.portfolio.directory)
        return {f"{directory}/INDEX.md", f"{directory}/index.json"}

    def validate_write(
        self,
        path: str,
        new_content: str,
        existing_content: str | None,
        *,
        allowed_paths: set[str],
        block_paths: set[str] | None = None,
    ) -> str:
        """Raise SafetyViolationError unless writing `new_content` to `path` is authorized."""
        path = normalize_repo_path(path)
        block_paths = block_paths or set()
        if any(_glob_match(path, p) for p in self.forbidden_patterns):
            raise SafetyViolationError(f"Writing to {path} is forbidden", path=path, rule="forbidden_path")
        if self.is_sensitive_path(path):
            raise SafetyViolationError(
                f"Writing to sensitive path {path} is forbidden", path=path, rule="sensitive_path"
            )
        if path not in allowed_paths and path not in block_paths:
            raise SafetyViolationError(f"{path} is not a managed path", path=path, rule="not_allowlisted")

        size = len(new_content.encode("utf-8"))
        if size > self.config.safety.max_generated_bytes:
            raise SafetyViolationError(
                f"{path} is {size} bytes, above safety.max_generated_bytes", path=path, rule="too_large"
            )

        blocking = [f.pattern for f in self.scan(new_content) if f.blocking]
        if blocking:
            raise SafetyViolationError(
                f"Generated content for {path} contains credential-like data ({', '.join(sorted(set(blocking)))})",
                path=path,
                rule="secret_in_output",
            )

        if existing_content is not None:
            if path in block_paths:
                self._validate_block_edit(path, existing_content, new_content)
            elif not self.is_owned(path, existing_content):
                raise SafetyViolationError(
                    f"{path} exists and is not managed by {MANAGED_BY}; refusing to overwrite",
                    path=path,
                    rule="not_owned",
                )
        return path

    @staticmethod
    def is_owned(path: str, content: str) -> bool:
        if path.endswith(".json"):
            return f'"managed_by": "{MANAGED_BY}"' in content
        return MARKDOWN_MARKER in content[:500]

    @staticmethod
    def _validate_block_edit(path: str, existing: str, new: str) -> None:
        def outside(text: str) -> str:
            if BLOCK_BEGIN in text and BLOCK_END in text:
                head, rest = text.split(BLOCK_BEGIN, 1)
                _, tail = rest.split(BLOCK_END, 1)
                return (head.rstrip("\n") + tail.lstrip("\n")).strip()
            return text.strip()

        if outside(existing) != outside(new):
            raise SafetyViolationError(
                f"Managed-block update would modify content outside the block in {path}",
                path=path,
                rule="block_scope",
            )

    def validate_commit(self, files: dict[str, str]) -> None:
        if len(files) > self.config.safety.max_files_per_commit:
            raise SafetyViolationError(
                f"Commit touches {len(files)} files, above safety.max_files_per_commit", rule="too_many_files"
            )
