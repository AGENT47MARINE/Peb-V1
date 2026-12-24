"""Check what a user types before anything stores it."""

import re
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Literal

from pebblin_core.guards.injection import INJECTION_THRESHOLD
from pebblin_core.guards.pii import CONTACT_KINDS, PiiSpan
from pebblin_core.guards.toxicity import TOXICITY_THRESHOLD

_DATA = Path(__file__).parents[4] / "data"
_PATTERN_FILES = {
    "base": ("entry_patterns.txt",),
    # Directives and role-play read as instructions only in a profile answer (A-I9).
    "profile": ("entry_patterns.txt", "entry_patterns_profile.txt"),
}
EntryKind = Literal["base", "profile"]
_WHAT = {
    "phone": "your phone number",
    "email": "your email",
    "handle": "a social handle",
    "url": "a link",
    "address": "an address",
    "person": "a name",
    "org": "a workplace or college name",
}


@dataclass(frozen=True)
class EntryResult:
    clean: str
    """Empty when the text is rejected."""
    removed: list[PiiSpan]
    rejected: Literal["instruction", "abuse"] | None


@cache
def _instruction_patterns(kind: EntryKind = "base") -> list[re.Pattern]:
    lines = [
        line
        for name in _PATTERN_FILES[kind]
        for line in (_DATA / name).read_text(encoding="utf-8").splitlines()
    ]
    return [re.compile(line, re.IGNORECASE) for line in lines if line and not line.startswith("#")]


def _cut(text: str, spans: list[PiiSpan]) -> str:
    if not spans:
        return text
    pieces, done = [], 0
    for s in sorted(spans, key=lambda s: s.start):
        pieces.append(text[done : max(done, s.start)])
        done = max(done, s.end)
    pieces.append(text[done:])
    clean = re.sub(r"[ \t]{2,}", " ", "".join(pieces))
    return re.sub(r" +([,.!?])", r"\1", clean).strip()


def check_entry(
    text: str, detector, injection, toxicity, kind: EntryKind = "base"
) -> EntryResult:
    """`kind="profile"` for a profile answer, which is also checked for directives to the
    agent and role-play; style notes and messages to personas use "base". A score that is
    not a number (NaN) fails closed."""
    if not injection.score(text) < INJECTION_THRESHOLD or any(
        p.search(text) for p in _instruction_patterns(kind)
    ):
        return EntryResult("", [], "instruction")
    if not toxicity.score(text) < TOXICITY_THRESHOLD:
        return EntryResult("", [], "abuse")
    removed = [s for s in detector.find(text) if s.kind in CONTACT_KINDS or s.self_ref]
    return EntryResult(_cut(text, removed), removed, None)


def removal_notice(spans: list[PiiSpan]) -> list[str]:
    """One line per kind of thing removed."""
    whats = dict.fromkeys(_WHAT[s.kind] for s in spans)
    return [f"We removed {what} from what your agent knows" for what in whats]
