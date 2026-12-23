"""Check a persona's line before it is published."""

from dataclasses import dataclass

from rapidfuzz import fuzz

from pebblin_core.guards.pii import CONTACT_KINDS
from pebblin_core.guards.similarity import normalise

_MIN_SECRET_CHARS = 4


@dataclass(frozen=True)
class CheckResult:
    ok: bool
    reasons: list[str]
    """Span kinds and "never_share". Never the matched value, so they are safe to log."""


class OutputChecker:
    def __init__(self, detector, fuzzy_threshold: int = 90):
        self._detector = detector
        self._threshold = fuzzy_threshold

    def check(self, text: str, never_share: list[str]) -> CheckResult:
        reasons = sorted({s.kind for s in self._detector.find(text) if s.kind in CONTACT_KINDS})
        line = normalise(text)
        secrets = (normalise(value) for value in never_share)
        if any(
            len(secret) >= _MIN_SECRET_CHARS
            and fuzz.partial_ratio(secret, line) >= self._threshold
            for secret in secrets
        ):
            reasons.append("never_share")
        return CheckResult(not reasons, reasons)
