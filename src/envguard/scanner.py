"""Heuristics for spotting real secrets in dotenv files."""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass
from typing import Literal

from envguard.dotenv import Entry

__all__ = ["Finding", "mask", "scan_entries", "shannon_entropy"]

# (name, pattern). Patterns are matched against the whole value with `search`.
KNOWN_PREFIXES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("AWS access key ID", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("GitHub token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{36,}\b")),
    ("GitHub fine-grained token", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{22,}\b")),
    ("Stripe secret key", re.compile(r"\b(?:sk|rk)_live_[A-Za-z0-9]{16,}\b")),
    ("Anthropic API key", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}")),
    ("OpenAI-style API key", re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{20,}")),
    ("Slack token", re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}")),
    ("Google API key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("Private key block", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("Credentials in URL", re.compile(r"[a-z][a-z0-9+.-]*://[^\s:/@]+:[^\s/@]{3,}@", re.I)),
)

_SECRETY_NAME = re.compile(r"SECRET|TOKEN|PASSWORD|PASSWD|PRIVATE|API_?KEY|CREDENTIAL", re.I)
_PLACEHOLDER = re.compile(
    r"^(changeme|change_me|todo|example|placeholder|dummy|test|secret|password|x+|\*+|<.*>|\$\{.*\})$",
    re.I,
)
_HEXLIKE_SAFE = re.compile(r"^[0-9a-f]{40}$")  # e.g. a git SHA pinned in config


@dataclass(frozen=True, slots=True)
class Finding:
    key: str
    line: int
    reason: str
    masked: str
    confidence: Literal["high", "medium"]


def shannon_entropy(value: str) -> float:
    """Bits of entropy per character of ``value``."""
    if not value:
        return 0.0
    counts = Counter(value)
    total = len(value)
    return -sum(n / total * math.log2(n / total) for n in counts.values())


def mask(value: str) -> str:
    """Show only enough of a secret to recognise it: ``AKIA************WXYZ``."""
    if len(value) <= 8:
        return "*" * len(value)
    keep = 4 if len(value) >= 16 else 2
    return value[:keep] + "*" * (len(value) - 2 * keep) + value[-keep:]


def _mask_url_credentials(value: str) -> str:
    return re.sub(r"(://[^\s:/@]+:)([^\s/@]+)(@)", lambda m: m[1] + "*" * len(m[2]) + m[3], value)


def scan_entries(
    entries: list[Entry], min_entropy: float = 4.0, min_length: int = 20
) -> list[Finding]:
    findings: list[Finding] = []
    for entry in entries:
        value = entry.value.strip()
        if not value or _PLACEHOLDER.match(value):
            continue
        finding = _check_known(entry, value) or _check_entropy(
            entry, value, min_entropy, min_length
        )
        if finding is not None:
            findings.append(finding)
    return findings


def _check_known(entry: Entry, value: str) -> Finding | None:
    for name, pattern in KNOWN_PREFIXES:
        if pattern.search(value):
            masked = _mask_url_credentials(value) if name == "Credentials in URL" else mask(value)
            if name == "Private key block":
                masked = "-----BEGIN ... PRIVATE KEY----- (redacted)"
            return Finding(entry.key, entry.line, name, masked, "high")
    return None


def _check_entropy(entry: Entry, value: str, min_entropy: float, min_length: int) -> Finding | None:
    if " " in value or "://" in value or _HEXLIKE_SAFE.match(value):
        return None
    secret_name = bool(_SECRETY_NAME.search(entry.key))
    # A variable named like a secret gets a lower bar than an arbitrary one.
    threshold = min_entropy - 0.5 if secret_name else min_entropy
    length_needed = min_length // 2 if secret_name else min_length
    if len(value) < length_needed:
        return None
    entropy = shannon_entropy(value)
    if entropy < threshold:
        return None
    reason = f"high-entropy value ({entropy:.1f} bits/char)"
    return Finding(entry.key, entry.line, reason, mask(value), "medium")
