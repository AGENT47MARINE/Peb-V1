"""Check a persona's line before it is published."""

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from rapidfuzz import fuzz

from pebblin_core.guards.pii import CONTACT_KINDS
from pebblin_core.guards.places import PLACES
from pebblin_core.guards.similarity import normalise

_MIN_FUZZY_CHARS = 4
_MIN_TOKEN_LETTERS = 4
_GENERIC = frozenset(
    # Workplace endings, which say nothing on their own.
    "services service labs lab analytics technologies technology tech solutions pvt ltd "
    "india indian limited private consultancy consulting consultants company corp "
    "corporation inc llp llc group systems software global international industries "
    "enterprises infotech digital media studio studios partners associates ventures capital "
    "finance financial insurance pharma foods retail networks network communications "
    "college university school institute academy hospital clinic bank foundation trust "
    "centre center office "
    # Address words.
    "road street lane cross main nagar colony layout sector apartment apartments society "
    "tower towers residency residence heights enclave phase block flat house plot floor "
    "near opposite east west north south "
    # Where a contact detail lives.
    "insta instagram gmail yahoo outlook hotmail rediffmail twitter facebook linkedin "
    "snapchat telegram whatsapp http https "
    # Ordinary words of four letters or more that a value may hold.
    "about after also back been from have here into just like more most much only over "
    "some such than that their them then there these they this those very what when where "
    "which while will with would your".split()
) | frozenset(word for place in PLACES for word in place.split())
"""Words of a never-share value that are not matched on their own. A city is on the card
already, as the region."""


@dataclass(frozen=True)
class CheckResult:
    ok: bool
    reasons: list[str]
    """Span kinds and "never_share". Never the matched value, so they are safe to log."""


class OutputChecker:
    def __init__(self, detector, fuzzy_threshold: int = 90):
        self.detector = detector
        self._threshold = fuzzy_threshold

    def check(
        self, text: str, never_share: Sequence[str], own_names: Iterable[str] = ()
    ) -> CheckResult:
        """`own_names`: the first names the speaker may say, their own and their date's
        (A31c). Without them, a never-share full name's first word is a leak too."""
        reasons = sorted({s.kind for s in self.detector.find(text) if s.kind in CONTACT_KINDS})
        if leaks(text, never_share, own_names, self._threshold):
            reasons.append("never_share")
        return CheckResult(not reasons, reasons)


def _has_word(word: str, line: str) -> bool:
    return re.search(rf"(?<!\w){re.escape(word)}(?!\w)", line) is not None


def _distinctive(word: str, own: set[str]) -> bool:
    return (
        sum(c.isalpha() for c in word) >= _MIN_TOKEN_LETTERS
        and word not in _GENERIC
        and word not in own
    )


def leaks(
    text: str, never_share: Sequence[str], own_names: Iterable[str] = (), threshold: int = 90
) -> bool:
    """True when `text` holds a never-share value, or part of one (A31, A-I1):

    - the value as whole words, in any case and with any punctuation, however short ("TCS");
    - nearly the value (fuzzy), only when the text is at least as long as the value, so a
      short line ("Ok.") never matches a piece of a long value ("Brookfield Residency");
    - for a value of several words, any distinctive word of it on its own ("Zorvathi" of
      "Asha Zorvathi"): four letters or more, not a generic workplace or address word, not
      a city, and never one of `own_names`, the first names the speaker may say (A31c).
    """
    line = normalise(text)
    own = {word for name in own_names for word in normalise(name).split()}
    for raw in never_share:
        value = normalise(raw)
        if not value or value in own:
            continue
        if _has_word(value, line):
            return True
        if (
            len(value) >= _MIN_FUZZY_CHARS
            and len(line) >= len(value)
            and fuzz.partial_ratio(value, line) >= threshold
        ):
            return True
        # The value's words as written: "@tanvi_bakes" is one word, not two.
        if len(raw.split()) > 1 and any(
            _distinctive(word, own) and _has_word(word, line) for word in value.split()
        ):
            return True
    return False


def mask_never_share[T](
    text: str, never_share: list[str], placeholder: T, own_names: Iterable[str] = ()
) -> str | T:
    """`text`, or `placeholder` if it leaks a value of `never_share`: stored text checked
    again, at read time, against the never-share lists as they are now (item 9). Pass both
    people's lists, and the two first names as `own_names`."""
    return placeholder if leaks(text, never_share, own_names) else text
