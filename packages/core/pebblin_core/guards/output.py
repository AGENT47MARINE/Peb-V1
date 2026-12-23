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
        if mentions(text, never_share, self._threshold):
            reasons.append("never_share")
        return CheckResult(not reasons, reasons)


def mentions(text: str, values: list[str], threshold: int = 90) -> bool:
    """True when `text` holds one of `values`, or nearly. Very short values are not matched."""
    line = normalise(text)
    return any(
        len(value) >= _MIN_SECRET_CHARS and fuzz.partial_ratio(value, line) >= threshold
        for value in map(normalise, values)
    )
