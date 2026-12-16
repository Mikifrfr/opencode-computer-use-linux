"""Sensitive-data detection and redaction (mirrors helper/Policy.cs Sensitive)."""

from __future__ import annotations

import re

# Patterns applied in order (same semantics as the C# regexes).
TOKEN_RE = re.compile(
    r"\b(?:sk-(?:ant-|proj-)?[A-Za-z0-9_\-]{20,}"
    r"|gh[pousr]_[A-Za-z0-9]{20,}"
    r"|github_pat_[A-Za-z0-9_]{20,}"
    r"|AKIA[0-9A-Z]{16}"
    r"|AIza[0-9A-Za-z_\-]{30,}"
    r"|xox[baprs]-[A-Za-z0-9\-]{10,}"
    r"|hf_[A-Za-z0-9]{20,})\b"
)
JWT_RE = re.compile(r"eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}")
PRIVATE_KEY_RE = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)"
)
CREDENTIAL_RE = re.compile(
    r"(?i)\b(?:password|passwd|pwd|passcode|hasło|haslo|secret|api[_\- ]?key"
    r"|access[_\- ]?token|refresh[_\- ]?token|auth[_\- ]?token|session[_\- ]?token"
    r"|token|client[_\- ]?secret)\s*[:=]\s*\S{3,}"
)
BEARER_RE = re.compile(r"(?i)\b(?:bearer\s+)[A-Za-z0-9_\-\.=]{16,}")
EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")
# 13..19 repetitions of digit plus optional single space/hyphen. Python's re
# supports lookbehind/lookahead identically for this fixed construct.
LONG_NUMBER_RE = re.compile(r"(?<!\d)(?:\d[ \-]?){13,19}(?!\d)")

PATTERNS = [TOKEN_RE, JWT_RE, PRIVATE_KEY_RE, CREDENTIAL_RE, BEARER_RE]


def luhn(s: str) -> bool:
    digits = [int(c) for c in s if "0" <= c <= "9"]
    if len(digits) < 13 or len(digits) > 19:
        return False
    total = 0
    dbl = False
    for d in reversed(digits):
        if dbl:
            d *= 2
            if d > 9:
                d -= 9
        total += d
        dbl = not dbl
    return total % 10 == 0


def looks_like_secret(text: str | None, include_emails: bool = False) -> bool:
    if not text:
        return False
    for p in PATTERNS:
        if p.search(text):
            return True
    for m in LONG_NUMBER_RE.finditer(text):
        if luhn(m.group(0)):
            return True
    if include_emails and EMAIL_RE.search(text):
        return True
    return False


def _redact_match(m: re.Match) -> str:
    raw = m.group(0)
    idx = -1
    for ch in (":", "="):
        i = raw.find(ch)
        if i != -1 and (idx == -1 or i < idx):
            idx = i
    if idx > 0:
        return raw[: idx + 1] + " [REDACTED]"
    return "[REDACTED]"


def redact(text: str | None, include_emails: bool = False) -> str | None:
    if not text:
        return text
    out = text
    for p in PATTERNS:
        out = p.sub(_redact_match, out)

    def _num(m: re.Match) -> str:
        return "[REDACTED-CARD]" if luhn(m.group(0)) else m.group(0)

    out = LONG_NUMBER_RE.sub(_num, out)
    if include_emails:
        out = EMAIL_RE.sub("[REDACTED-EMAIL]", out)
    return out
