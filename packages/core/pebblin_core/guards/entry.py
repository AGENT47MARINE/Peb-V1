"""Check what a user types before anything stores it."""

import re
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Literal

from pebblin_core.guards.injection import INJECTION_THRESHOLD
from pebblin_core.guards.name_insults import is_insult, word_count
from pebblin_core.guards.pii import CONTACT_KINDS, PiiSpan, phone_digits, sentence_ends
from pebblin_core.guards.toxicity import TOXICITY_THRESHOLD

_DATA = Path(__file__).parents[4] / "data"
_PATTERN_FILES = {
    "base": ("entry_patterns.txt",),
    # Directives and role-play read as instructions only in a profile answer (A-I9).
    "profile": ("entry_patterns.txt", "entry_patterns_profile.txt"),
    "name": ("entry_patterns.txt", "entry_patterns_profile.txt"),
}
EntryKind = Literal["base", "profile", "name"]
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


def _with_sentences(text: str, contacts: list[PiiSpan]) -> list[tuple[int, int]]:
    """(start, end) of the sentences each contact stands in: cutting the value alone left
    "Call me on if you doubt it." (A4)."""
    ends = sentence_ends(text, [(c.start, c.end) for c in contacts])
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
    """`text` with each phone number written as its digits, together, and nothing else changed."""
    pieces, done = [], 0
    for s in detector.find(text):
        digits = "".join(c for c in phone_digits(s.text) if c.isdecimal())
        if s.kind == "phone" and s.start >= done and digits:
            pieces += [text[done : s.start], digits]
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


def is_whole_name(text: str, found: list[PiiSpan]) -> bool:
    """Whether a name or employer in `found` covers `text`, bar emoji and punctuation. The
    models may find a part of a name as well as the whole; the whole decides."""
    return any(
        s.kind not in CONTACT_KINDS
        and not any(c.isalnum() for c in text[: s.start] + text[s.end :])
        for s in found
    )


def check_entry(
    text: str, detector, injection, toxicity, kind: EntryKind = "base"
) -> EntryResult:
    """`kind="profile"` for a profile answer, which is also checked for directives to the
    agent and role-play; style notes and messages to personas use "base". "name" is a first
    name: as a profile answer, but a list judges abuse (D3), and the model only a phrase that
    nobody is called ("Go to hell", F2). A score that is not a number (NaN) fails closed."""
    if any(p.search(text) for p in _instruction_patterns(kind)) or _injected(
        text, detector, injection
    ):
        return EntryResult("", [], "instruction")
    if kind == "name" and is_insult(text):
        return EntryResult("", [], "abuse")
    found = detector.find(text)
    a_name = kind == "name" and (word_count(text) < 2 or is_whole_name(text, found))
    if not a_name and not toxicity.score(text) < TOXICITY_THRESHOLD:
        return EntryResult("", [], "abuse")
    removed = [s for s in found if s.kind in CONTACT_KINDS or s.self_ref]
    return EntryResult(_cut(text, removed), removed, None, found)


def removal_notice(cuts: list[tuple[str, list[PiiSpan]]]) -> list[str]:
    """One line per kind of thing removed from the texts in `cuts`, each with its spans. A
    contact took its sentence along, and the line says so, and whether it was more than one."""
    contacts: dict[str, set] = {}
    names: dict[str, None] = {}
    for i, (text, spans) in enumerate(cuts):
        cut = [s for s in spans if s.kind in CONTACT_KINDS]
        for span, sentence in zip(cut, _with_sentences(text, cut)):
            contacts.setdefault(span.kind, set()).add((i, sentence))
        names |= dict.fromkeys(s.kind for s in spans if s.kind not in CONTACT_KINDS)
    whats = [
        f"the sentence{'s' if len(sentences) > 1 else ''} with {_WHAT[kind]}"
        for kind, sentences in contacts.items()
    ]
    whats += [_WHAT[kind] for kind in names]
    return [f"We removed {what} from what your agent knows" for what in whats]


_TAKE_OUT = {
    "phone": "phone number",
    "email": "email address",
    "handle": "social handle",
    "url": "link",
    "address": "address",
    "person": "name",
    "org": "workplace or college name",
}
_CONTACT_ONLY = "That answer was only contact details. Write something about yourself instead."


def refusal(text: str, spans: list[PiiSpan], *, answer: bool = True) -> str:
    """What to say when cutting `spans` left nothing of a text, which is then not stored: so
    never that something "was removed" (D4). `answer`: a profile answer, not a message."""
    contacts = [s for s in spans if s.kind in CONTACT_KINDS]
    inside = {i for s in contacts for i in range(s.start, s.end)}
    if answer and not any(c.isalnum() for i, c in enumerate(text) if i not in inside):
        return _CONTACT_ONLY
    kinds = {s.kind for s in contacts or spans}
    what = _TAKE_OUT[kinds.pop()] if len(kinds) == 1 else "contact details"
    return f"Take out the {what} and try again."
