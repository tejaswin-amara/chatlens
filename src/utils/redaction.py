"""Deterministic PII and secret redaction module conforming to [R-BAN-4]."""

from __future__ import annotations

import re

# Canonical compiled secret/token patterns
BOT_TOKEN_RE = re.compile(r"\b(?:bot)?\d{8,12}:[A-Za-z0-9_-]{20,45}\b")
GOOGLE_API_KEY_RE = re.compile(r"\bAIza[0-9A-Za-z\-_]{30,40}\b")
GEMINI_API_KEY_RE = re.compile(r"\bAQ\.[A-Za-z0-9_-]{25,}\b")
GITHUB_TOKEN_RE = re.compile(r"\b(?:ghp|github_pat)_[A-Za-z0-9_]+\b")
OPENAI_KEY_RE = re.compile(r"\bsk-[A-Za-z0-9_-]{10,}\b")
BEARER_TOKEN_RE = re.compile(r"(?:Bearer\s+|token=)[A-Za-z0-9_\-\.]{8,}", re.IGNORECASE)

# Canonical compiled national/student ID patterns
ROLL_NO_RE = re.compile(r"\b2\d{9}\b")  # 10-digit student roll number (e.g. 2500000001)
AADHAAR_RE = re.compile(r"\b[2-9]\d{3}[\s\-]?\d{4}[\s\-]?\d{4}\b")
RRN_RE = re.compile(r"\b\d{6}[\s\-]?[1-8]\d{6}\b")
MYNUMBER_RE = re.compile(r"\b\d{4}[\s\-]?\d{4}[\s\-]?\d{4}\b")

# Canonical compiled contact & URL patterns
PHONE_IN_RE = re.compile(r"(?:\+91[\-\s]?)?[6-9]\d{9}\b")
PHONE_GENERAL_RE = re.compile(
    r"(?<!\d)(?:\+?\d{1,3}[-.\s]?)?(?:\(?\d{3}\)?[-.\s]?\d{3}[-.\s]?\d{4}|\d{5}[-.\s]\d{5}|\d{10})(?!\d)"
)
EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
URL_RE = re.compile(r"https?://\S+")

_REDACTION_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (BOT_TOKEN_RE, "[TOKEN]"),
    (GOOGLE_API_KEY_RE, "[TOKEN]"),
    (GEMINI_API_KEY_RE, "[TOKEN]"),
    (GITHUB_TOKEN_RE, "[TOKEN]"),
    (OPENAI_KEY_RE, "[TOKEN]"),
    (BEARER_TOKEN_RE, "[TOKEN]"),
    (RRN_RE, "[ID]"),
    (AADHAAR_RE, "[ID]"),
    (MYNUMBER_RE, "[ID]"),
    (ROLL_NO_RE, "[ID]"),
    (PHONE_IN_RE, "[PHONE]"),
    (PHONE_GENERAL_RE, "[PHONE]"),
    (EMAIL_RE, "[EMAIL]"),
    (URL_RE, "[URL]"),
)


def apply_redaction_rules(
    text: str, rules: tuple[tuple[re.Pattern[str], str], ...] | list[tuple[re.Pattern[str], str]]
) -> str:
    """Apply compiled (pattern, replacement) redaction rules sequentially."""
    if not text:
        return ""
    redacted = text
    for pattern, replacement in rules:
        redacted = pattern.sub(replacement, redacted)
    return redacted


def redact_pii(text: str) -> str:
    """Deterministically redact PII and credentials from text."""
    return apply_redaction_rules(text, _REDACTION_RULES)


# Backwards-compatible alias for callers expecting _redact_forbidden_ids
_redact_forbidden_ids = redact_pii
