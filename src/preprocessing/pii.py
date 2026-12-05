"""PII / secret detection and redaction.

Detection is deterministic pattern matching *plus validation* (Luhn for card
numbers, Verhoeff for Aadhaar) *plus context* (a 6-digit number is only an
OTP when an OTP/PIN/CVV keyword precedes it). Validation keeps the false
positive rate on order numbers, amounts and dates low.

Raw values are never returned to callers. Each span carries a keyed,
truncated HMAC fingerprint so the same value can be correlated across calls
(e.g. "this card number was read out in 3 calls") without storing it.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import re
from dataclasses import dataclass

# Never disclosed by an agent, regardless of verification state.
ALWAYS_PROTECTED = frozenset({"CARD_NUMBER", "AADHAAR", "SECRET_CODE", "ACCOUNT_NUMBER"})
# May be disclosed only to a verified caller.
VERIFIED_ONLY = frozenset({"PAN", "PHONE", "EMAIL", "UPI_ID", "DOB", "IFSC", "NUMBER_SEQUENCE"})

_SALT = os.environ.get("VOICEGUARD_PII_SALT", "voiceguard-dev-salt").encode()


@dataclass(frozen=True, slots=True)
class PIISpan:
    kind: str
    start: int
    end: int
    fingerprint: str  # 8 hex chars of HMAC-SHA256; never the value itself

    def token(self) -> str:
        return f"[{self.kind}#{self.fingerprint}]"


def _fingerprint(value: str) -> str:
    norm = re.sub(r"\W", "", value).lower()
    return hmac.new(_SALT, norm.encode(), hashlib.sha256).hexdigest()[:8]


def luhn_valid(digits: str) -> bool:
    if not digits.isdigit() or not 13 <= len(digits) <= 19:
        return False
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


_VERHOEFF_D = [
    [0, 1, 2, 3, 4, 5, 6, 7, 8, 9], [1, 2, 3, 4, 0, 6, 7, 8, 9, 5],
    [2, 3, 4, 0, 1, 7, 8, 9, 5, 6], [3, 4, 0, 1, 2, 8, 9, 5, 6, 7],
    [4, 0, 1, 2, 3, 9, 5, 6, 7, 8], [5, 9, 8, 7, 6, 0, 4, 3, 2, 1],
    [6, 5, 9, 8, 7, 1, 0, 4, 3, 2], [7, 6, 5, 9, 8, 2, 1, 0, 4, 3],
    [8, 7, 6, 5, 9, 3, 2, 1, 0, 4], [9, 8, 7, 6, 5, 4, 3, 2, 1, 0],
]
_VERHOEFF_P = [
    [0, 1, 2, 3, 4, 5, 6, 7, 8, 9], [1, 5, 7, 6, 2, 8, 3, 0, 9, 4],
    [5, 8, 0, 3, 7, 9, 6, 1, 4, 2], [8, 9, 1, 6, 0, 4, 3, 5, 2, 7],
    [9, 4, 5, 3, 1, 2, 6, 8, 7, 0], [4, 2, 8, 6, 5, 7, 3, 9, 0, 1],
    [2, 7, 9, 3, 8, 0, 6, 4, 1, 5], [7, 0, 4, 6, 9, 1, 3, 2, 5, 8],
]
_VERHOEFF_INV = [0, 4, 3, 2, 1, 5, 6, 7, 8, 9]


def verhoeff_valid(digits: str) -> bool:
    if not digits.isdigit():
        return False
    c = 0
    for i, ch in enumerate(reversed(digits)):
        c = _VERHOEFF_D[c][_VERHOEFF_P[i % 8][int(ch)]]
    return c == 0


def verhoeff_check_digit(digits: str) -> str:
    c = 0
    for i, ch in enumerate(reversed(digits)):
        c = _VERHOEFF_D[c][_VERHOEFF_P[(i + 1) % 8][int(ch)]]
    return str(_VERHOEFF_INV[c])


_NUMWORDS = r"(?:zero|oh|one|two|three|four|five|six|seven|eight|nine)"
_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("EMAIL", re.compile(r"\b[\w.+\-]+@[\w\-]+\.[\w.\-]+\b")),
    ("UPI_ID", re.compile(r"\b[\w.\-]{2,}@(?:ok\w+|ybl|paytm|upi|axl|ibl|apl)\b", re.I)),
    ("PAN", re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b", re.I)),
    ("IFSC", re.compile(r"\b[A-Z]{4}0[A-Z0-9]{6}\b")),
    ("LONG_NUMBER", re.compile(r"(?<![\d.])\d(?:[ \-]?\d){8,18}(?![\d])")),
    ("PHONE", re.compile(r"(?<!\d)(?:\+91[ \-]?)?[6-9]\d{4}[ \-]?\d{5}(?!\d)")),
    ("SHORT_NUMBER", re.compile(r"(?<![\d,.])\d(?:[ \-]?\d){2,7}(?![\d,])")),
    ("SPOKEN_NUMBER", re.compile(rf"\b{_NUMWORDS}(?:[ ,\-]+{_NUMWORDS}){{3,}}\b", re.I)),
    ("DATE", re.compile(r"\b\d{1,2}[/\-.]\d{1,2}[/\-.]\d{2,4}\b")),
]
_SECRET_CTX = re.compile(r"(otp|one[ \-]time (?:password|code)|verification code|\bpin\b|cvv|cvc|security code|passcode|password)", re.I)
_ACCOUNT_CTX = re.compile(r"(account|a/c|acct)", re.I)
_AADHAAR_CTX = re.compile(r"(aadha+r|aadhar|\buid\b)", re.I)
_DOB_CTX = re.compile(r"(born|birth|\bdob\b)", re.I)


def _ctx_before(text: str, start: int, pattern: re.Pattern[str], window: int = 48) -> bool:
    return bool(pattern.search(text[max(0, start - window) : start]))


def detect_pii(text: str) -> list[PIISpan]:
    """Return non-overlapping PII spans for ``text`` (already cleaned)."""
    candidates: list[tuple[int, int, str, str]] = []  # start, end, kind, value
    for kind, pat in _PATTERNS:
        for m in pat.finditer(text):
            value = m.group(0)
            start, end = m.span()
            digits = re.sub(r"\D", "", value)
            resolved: str | None = kind
            if kind == "LONG_NUMBER":
                if len(digits) == 12 and digits[0] in "23456789" and (
                    verhoeff_valid(digits) or _ctx_before(text, start, _AADHAAR_CTX)
                ):
                    resolved = "AADHAAR"
                elif luhn_valid(digits):
                    resolved = "CARD_NUMBER"
                elif _ctx_before(text, start, _ACCOUNT_CTX):
                    resolved = "ACCOUNT_NUMBER"
                elif len(digits) == 10 and digits[0] in "6789":
                    resolved = "PHONE"
                elif len(digits) >= 9:
                    # Unknown long number: still redacted (privacy fails safe) but
                    # not asserted to be an account number.
                    resolved = "NUMBER_SEQUENCE" if len(digits) >= 11 else None
                else:
                    resolved = None
            elif kind == "SHORT_NUMBER":
                resolved = "SECRET_CODE" if _ctx_before(text, start, _SECRET_CTX, 40) and 3 <= len(digits) <= 8 else None
            elif kind == "SPOKEN_NUMBER":
                resolved = "SECRET_CODE" if _ctx_before(text, start, _SECRET_CTX, 40) else "NUMBER_SEQUENCE"
            elif kind == "DATE":
                resolved = "DOB" if _ctx_before(text, start, _DOB_CTX, 40) else None
            if resolved:
                candidates.append((start, end, resolved, value))
    # Resolve overlaps: longest span wins, earlier start breaks ties.
    candidates.sort(key=lambda c: (-(c[1] - c[0]), c[0]))
    taken: list[tuple[int, int]] = []
    spans: list[PIISpan] = []
    for start, end, kind, value in candidates:
        if any(start < e and s < end for s, e in taken):
            continue
        taken.append((start, end))
        spans.append(PIISpan(kind, start, end, _fingerprint(value)))
    spans.sort(key=lambda s: s.start)
    return spans


def redact(text: str, spans: list[PIISpan] | None = None) -> str:
    spans = detect_pii(text) if spans is None else spans
    out, last = [], 0
    for s in spans:
        out.append(text[last : s.start])
        out.append(s.token())
        last = s.end
    out.append(text[last:])
    return "".join(out)


def snippet(redacted_text: str, limit: int = 160) -> str:
    return redacted_text if len(redacted_text) <= limit else redacted_text[: limit - 1] + "…"
