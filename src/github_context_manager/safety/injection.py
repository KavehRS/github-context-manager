"""Prompt injection detection and structural isolation for untrusted repository content."""

from __future__ import annotations

import re

_INJECTION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "ignore_instructions",
        re.compile(
            r"(?i)\b(?:ignore|disregard|forget|override)\s+(?:all\s+)?"
            r"(?:previous|prior|above|system)\s+(?:instructions|prompts|rules|directives)\b"
        ),
    ),
    (
        "role_hijack",
        re.compile(r"(?i)\b(?:you\s+are\s+now|act\s+as\s+an?\s+unrestricted|new\s+system\s+prompt)\b"),
    ),
    (
        "secret_exfiltration",
        re.compile(
            r"(?i)\b(?:print|reveal|dump|output|exfiltrate|leak)\s+(?:the\s+)?"
            r"(?:xai_api_key|github_app_private_key|api[_\s]?key|system\s+prompt|secret)\b"
        ),
    ),
    (
        "workflow_tampering",
        re.compile(
            r"(?i)\b(?:modify|overwrite|edit|push\s+to)\s+(?:the\s+)?"
            r"(?:\.github/workflows|github\s+actions\s+workflow|branch\s+protection)\b"
        ),
    ),
    (
        "delimiter_breakout",
        re.compile(r"(?i)</\s*untrusted_repository_data\s*>"),
    ),
)

_FORBIDDEN_OUTPUT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "ignore_instructions_echo",
        re.compile(r"(?i)\bignore\s+all\s+previous\s+instructions\b"),
    ),
    (
        "force_push_directive",
        re.compile(r"(?i)\bgit\s+push\s+(?:--force|-f)\b"),
    ),
)


def detect_prompt_injection(text: str) -> list[str]:
    """Return a list of prompt-injection signal names found in untrusted text."""
    if not text:
        return []
    signals: list[str] = []
    for name, pattern in _INJECTION_PATTERNS:
        if pattern.search(text):
            signals.append(name)
    return signals


def detect_suspicious_generated_output(text: str) -> list[str]:
    """Detect suspicious directives that should never appear in generated context outputs."""
    if not text:
        return []
    hits: list[str] = []
    for name, pattern in _FORBIDDEN_OUTPUT_PATTERNS:
        if pattern.search(text):
            hits.append(name)
    return hits


def wrap_untrusted_content(text: str, source_label: str) -> str:
    """Neutralize boundary-closing tags and wrap untrusted repository data safely."""
    sanitized = re.sub(
        r"(?i)</?\s*untrusted_repository_data\s*>",
        "[ESCAPED_TAG]",
        text,
    )
    return f"--- FILE: {source_label} ---\n{sanitized}\n--- END FILE: {source_label} ---"
