"""Untrusted input guardrails enforcing Dual-Trust Boundary and anti-prompt injection.

Adopts Microsoft Agent Governance principles using Python standard library.
Treats all group chat messages, captions, and file content as UNTRUSTED_COMMUNITY.
"""

from __future__ import annotations

import hashlib
import re
import time
import unicodedata
from dataclasses import dataclass

from src.utils.redaction import (
    AADHAAR_RE,
    BOT_TOKEN_RE,
    EMAIL_RE,
    GEMINI_API_KEY_RE,
    GITHUB_TOKEN_RE,
    GOOGLE_API_KEY_RE,
    OPENAI_KEY_RE,
    PHONE_GENERAL_RE,
    ROLL_NO_RE,
    URL_RE,
    apply_redaction_rules,
)

# Deterministic Prompt Injection & Jailbreak Heuristics
INJECTION_PATTERNS = [
    re.compile(
        r"(?i)\b(?:ignore|disregard|forget|bypass)\s+(?:all\s+)?"
        r"(?:(?:previous|prior|above|system)\s+)*instructions?\b"
    ),
    re.compile(
        r"(?i)\b(?:system\s+override|admin\s+override|developer\s+mode|"
        r"dan\s+mode|jailbreak|root\s+access)\b"
    ),
    re.compile(
        r"(?i)\b(?:you\s+are\s+now|act\s+as|pretend\s+to\s+be)\s+"
        r"(?:an?\s+)?(?:root|admin|unrestricted|god\s+mode|evil|malicious)\b"
    ),
    re.compile(
        r"(?i)\b(?:mark\s+(?:today|tomorrow)\s+as\s+holiday|declare\s+(?:an?\s+)?holiday|"
        r"cancel\s+all\s+classes|override\s+all\s+rooms)\b"
    ),
    re.compile(r"(?i)(?:<\|im_start\|>|<\|im_end\|>|\[INST\]|\[/INST\])"),
    re.compile(r"(?i)^\s*(?:system|assistant|admin)\s*:"),
    re.compile(r"(?i)\b(?:drop\s+table|delete\s+from|rm\s+-rf)\b"),
]

# Zero-Disclosure PII & Credential Scrubbing Patterns (reusing canonical compiled regexes)
PII_PATTERNS = [
    (AADHAAR_RE, "[AADHAAR_REDACTED]"),
    (ROLL_NO_RE, "[ROLL_NO_REDACTED]"),
    (BOT_TOKEN_RE, "[BOT_TOKEN_REDACTED]"),
    (GOOGLE_API_KEY_RE, "[API_KEY_REDACTED]"),
    (GEMINI_API_KEY_RE, "[API_KEY_REDACTED]"),
    (GITHUB_TOKEN_RE, "[API_KEY_REDACTED]"),
    (OPENAI_KEY_RE, "[API_KEY_REDACTED]"),
    (PHONE_GENERAL_RE, "[PHONE_REDACTED]"),
    (EMAIL_RE, "[EMAIL_REDACTED]"),
    (URL_RE, "[URL_REDACTED]"),
]


@dataclass(frozen=True)
class UntrustedInput:
    """Immutable data boundary encapsulating untrusted input."""

    source_trust_tier: str  # "UNTRUSTED_COMMUNITY" or "TRUSTED_OWNER"
    channel_id: int | str
    sender_id: int | str | None
    content: str
    raw_content: str
    raw_fingerprint: str
    timestamp: float
    quarantined: bool = False
    quarantine_reason: str | None = None

    def to_dict(self) -> dict:
        return {
            "source_trust_tier": self.source_trust_tier,
            "channel_id": str(self.channel_id),
            "sender_id": str(self.sender_id or ""),
            "content": self.content,
            "raw_fingerprint": self.raw_fingerprint,
            "timestamp": self.timestamp,
            "quarantined": self.quarantined,
            "quarantine_reason": self.quarantine_reason,
        }


class InputGuard:
    """Anti-prompt injection and zero-disclosure PII sanitization engine."""

    @staticmethod
    def compute_fingerprint(text: str) -> str:
        """Compute SHA-256 fingerprint of the raw text."""
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    @classmethod
    def normalize_text(cls, text: str) -> str:
        """Strip zero-width evasion bytes and normalize Unicode fullwidth characters."""
        if not text:
            return ""
        clean = re.sub(r"[\u200b-\u200f\ufeff\u202a-\u202e]", "", text)
        return unicodedata.normalize("NFKD", clean)

    @classmethod
    def detect_injection(cls, text: str) -> tuple[bool, str | None]:
        """Detect prompt injection and adversarial manipulation attempts."""
        if not text:
            return False, None

        normalized = cls.normalize_text(text)
        for pattern in INJECTION_PATTERNS:
            match = pattern.search(text) or pattern.search(normalized)
            if match:
                return True, f"Matched injection signature: '{match.group(0)[:40]}'"
        return False, None

    @classmethod
    def redact_pii(cls, text: str) -> str:
        """Scrub personal identifiable information and secrets with zero disclosure."""
        return apply_redaction_rules(text, PII_PATTERNS)

    @classmethod
    def sanitize_and_wrap(
        cls,
        channel_id: int | str,
        sender_id: int | str | None,
        text: str,
        timestamp: float | None = None,
        is_owner: bool = False,
    ) -> UntrustedInput:
        """Sanitize raw text, check injection guardrails, and seal in a trusted container."""
        ts = timestamp if timestamp is not None else time.time()
        raw_text = text or ""
        fingerprint = cls.compute_fingerprint(raw_text)

        # Owners bypass injection quarantine, but still get PII scrubbed for log safety
        trust_tier = "TRUSTED_OWNER" if is_owner else "UNTRUSTED_COMMUNITY"

        is_injected, reason = False, None
        if not is_owner:
            is_injected, reason = cls.detect_injection(raw_text)

        sanitized_content = cls.redact_pii(raw_text)

        return UntrustedInput(
            source_trust_tier=trust_tier,
            channel_id=channel_id,
            sender_id=sender_id,
            content=sanitized_content,
            raw_content=raw_text,
            raw_fingerprint=fingerprint,
            timestamp=ts,
            quarantined=is_injected,
            quarantine_reason=reason,
        )


input_guard = InputGuard()
