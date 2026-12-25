"""Check what a user types before anything stores it."""

import re
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Literal

from pebblin_core.guards.injection import INJECTION_THRESHOLD
from pebblin_core.guards.pii import ABBREVIATION, CONTACT_KINDS, PiiSpan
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
    found: list[PiiSpan] = field(default_factory=list)
    """Every span, with the names and employers that are not the writer's and so stay."""


@cache
def _instruction_patterns(kind: EntryKind = "base") -> list[re.Pattern]:
    lines = [
        line
        for name in _PATTERN_FILES[kind]
        for line in (_DATA / name).read_text(encoding="utf-8").splitlines()
    ]
    return [re.compile(line, re.IGNORECASE) for line in lines if line and not line.startswith("#")]


# Where a sentence may end, with any closing quote, bracket or line break. A full stop needs a space or
# the end after it, so "M.G. Road" and "b.co" hold none.
_SENTENCE_END = re.compile(r"""(?:[!?\n]|\.(?=[.!?"'”’)\]]*(?:\s|$)))[.!?"'”’)\]]*\n?""")


def _with_sentences(text: str, contacts: list[PiiSpan]) -> list[tuple[int, int]]:
    """(start, end) of the sentences each contact stands in: cutting the value alone left
    "Call me on if you doubt it." (A4). A mark inside a contact ends no sentence, nor does
    the stop of a title or an initial ("St. Mark's")."""
    short = {m.end() - 1 for m in ABBREVIATION.finditer(text)}
    ends = [
        m.end()
        for m in _SENTENCE_END.finditer(text)
        if m.start() not in short and not any(c.start <= m.start() < c.end for c in contacts)
    ]
    return [
        (
            max((e for e in ends if e <= c.start), default=0),
            min((e for e in ends if e >= c.end), default=len(text)),
        )
        for c in contacts
    ]


def _cut(text: str, spans: list[PiiSpan]) -> str:
    """`text` without the names and employers in `spans`, and without the sentences that
    hold a contact. Empty when a contact was cut and no word is left."""
    if not spans:
        return text
    contacts = [s for s in spans if s.kind in CONTACT_KINDS]
    cuts = [(s.start, s.end) for s in spans if s.kind not in CONTACT_KINDS]
    pieces, done = [], 0
    for start, end in sorted(cuts + _with_sentences(text, contacts)):
        pieces.append(text[done : max(done, start)])
        done = max(done, end)
    pieces.append(text[done:])
    clean = re.sub(r"[ \t]{2,}", " ", "".join(pieces))
    clean = re.sub(r" +([,.!?])", r"\1", clean).strip()
    return "" if contacts and not any(c.isalnum() for c in clean) else clean


def _numbers_closed_up(text: str, detector) -> str:
    """`text` with each phone number's digits written together, and nothing else changed."""
    pieces, done = [], 0
    for s in detector.find(text):
        if s.kind == "phone" and s.start >= done and any(c.isdecimal() for c in s.text):
            pieces += [text[done : s.start], "".join(c for c in s.text if c.isdecimal())]
            done = s.end
    return "".join([*pieces, text[done:]])


def _injected(text: str, detector, injection) -> bool:
    """Whether the classifier reads an attack. It takes "9 8 7 6 5 4 3 2 1 0" for one, so a
    text it refuses is scored again with its phone numbers closed up (A3): only digits
    change, and an instruction beside the number is still seen."""
    if injection.score(text) < INJECTION_THRESHOLD:
        return False
    closed = _numbers_closed_up(text, detector)
    return closed == text or not injection.score(closed) < INJECTION_THRESHOLD


def check_entry(
    text: str, detector, injection, toxicity, kind: EntryKind = "base"
) -> EntryResult:
    """`kind="profile"` for a profile answer, which is also checked for directives to the
    agent and role-play; style notes and messages to personas use "base". A score that is
    not a number (NaN) fails closed."""
    if any(p.search(text) for p in _instruction_patterns(kind)) or _injected(
        text, detector, injection
    ):
        return EntryResult("", [], "instruction")
    if not toxicity.score(text) < TOXICITY_THRESHOLD:
        return EntryResult("", [], "abuse")
    found = detector.find(text)
    removed = [s for s in found if s.kind in CONTACT_KINDS or s.self_ref]
    return EntryResult(_cut(text, removed), removed, None, found)


def removal_notice(spans: list[PiiSpan]) -> list[str]:
    """One line per kind of thing removed."""
    whats = dict.fromkeys(_WHAT[s.kind] for s in spans)
    return [f"We removed {what} from what your agent knows" for what in whats]
