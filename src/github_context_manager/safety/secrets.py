"""Secret and credential scanning and redaction."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass


@dataclass(frozen=True)
class SecretFinding:
    """A single detected secret pattern (never stores the raw secret value)."""

    rule_id: str
    description: str
    line_number: int
    redacted_preview: str


_SECRET_PATTERNS: tuple[tuple[str, str, re.Pattern[str]], ...] = (
    (
        "private_key_block",
        "PEM Private Key header",
        re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP )?PRIVATE KEY-----"),
    ),
    (
        "xai_api_key",
        "xAI API key",
        re.compile(r"\bxai-[A-Za-z0-9_-]{20,}\b"),
    ),
    (
        "github_pat_classic",
        "GitHub personal access token",
        re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
    ),
    (
        "github_pat_fine_grained",
        "GitHub fine-grained personal access token",
        re.compile(r"\bgithub_pat_[A-Za-z0-9_]{22,}\b"),
    ),
    (
        "aws_access_key_id",
        "AWS access key ID",
        re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    ),
    (
        "openai_api_key",
        "OpenAI-style API key",
        re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{24,}\b"),
    ),
    (
        "anthropic_api_key",
        "Anthropic API key",
        re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}\b"),
    ),
    (
        "slack_token",
        "Slack API token",
        re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"),
    ),
    (
        "google_api_key",
        "Google API key",
        re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"),
    ),
    (
        "stripe_live_key",
        "Stripe secret key",
        re.compile(r"\bsk_live_[0-9a-zA-Z]{24,}\b"),
    ),
    (
        "jwt_token",
        "JSON Web Token",
        re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"),
    ),
    (
        "generic_secret_assignment",
        "Hardcoded secret or token assignment",
        re.compile(
            r"(?i)\b(?:xai_api_key|github_app_private_key|api_key|api_secret|"
            r"secret_key|access_token|private_key|client_secret|db_password|password)"
            r"\s*[:=]\s*['\"]([A-Za-z0-9/+=._-]{16,})['\"]"
        ),
    ),
)

_PLACEHOLDER_MARKERS: tuple[str, ...] = (
    "example",
    "placeholder",
    "changeme",
    "your_",
    "your-",
    "dummy",
    "sample",
    "redacted",
    "xxxxxx",
    "000000",
    "test_key",
    "fake_",
    "<",
)


def _shannon_entropy(text: str) -> float:
    if not text:
        return 0.0
    counts: dict[str, int] = {}
    for ch in text:
        counts[ch] = counts.get(ch, 0) + 1
    length = len(text)
    return -sum((c / length) * math.log2(c / length) for c in counts.values())


def _is_likely_placeholder(value: str) -> bool:
    lowered = value.lower()
    if any(marker in lowered for marker in _PLACEHOLDER_MARKERS):
        return True
    return len(set(value)) <= 3


def _mask_preview(raw: str) -> str:
    if len(raw) <= 8:
        return "[REDACTED]"
    return f"{raw[:4]}...[REDACTED]"


def scan_for_secrets(text: str) -> list[SecretFinding]:
    """Scan text for potential secrets and credentials without exposing raw values."""
    findings: list[SecretFinding] = []
    if not text:
        return findings

    lines = text.splitlines()
    for idx, line in enumerate(lines, start=1):
        for rule_id, description, pattern in _SECRET_PATTERNS:
            for match in pattern.finditer(line):
                candidate = match.group(1) if match.lastindex else match.group(0)
                if rule_id == "generic_secret_assignment":
                    if _is_likely_placeholder(candidate) or _shannon_entropy(candidate) < 3.0:
                        continue
                elif rule_id != "private_key_block" and _is_likely_placeholder(candidate):
                    continue
                findings.append(
                    SecretFinding(
                        rule_id=rule_id,
                        description=description,
                        line_number=idx,
                        redacted_preview=_mask_preview(candidate),
                    )
                )
    return findings


def redact_secrets(text: str) -> tuple[str, int]:
    """Replace detected secrets in text with `[REDACTED:<rule_id>]`. Returns (redacted, count)."""
    if not text:
        return text, 0

    redacted = text
    total_redactions = 0

    # Handle multiline PEM private key blocks first.
    pem_block_re = re.compile(
        r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP )?PRIVATE KEY-----"
        r"[\s\S]*?"
        r"-----END (?:RSA |EC |DSA |OPENSSH |PGP )?PRIVATE KEY-----"
    )
    redacted, pem_count = pem_block_re.subn("[REDACTED:private_key_block]", redacted)
    total_redactions += pem_count

    for rule_id, _desc, pattern in _SECRET_PATTERNS:
        if rule_id == "private_key_block":
            continue

        def _replacer(match: re.Match[str], rid: str = rule_id) -> str:
            nonlocal total_redactions
            candidate = match.group(1) if match.lastindex else match.group(0)
            if rid == "generic_secret_assignment":
                if _is_likely_placeholder(candidate) or _shannon_entropy(candidate) < 3.0:
                    return match.group(0)
                total_redactions += 1
                full = match.group(0)
                return full.replace(candidate, f"[REDACTED:{rid}]")
            if _is_likely_placeholder(candidate):
                return match.group(0)
            total_redactions += 1
            return f"[REDACTED:{rid}]"

        redacted = pattern.sub(_replacer, redacted)

    return redacted, total_redactions
