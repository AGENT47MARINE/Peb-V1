"""Check a persona's line before it is published."""

import re
import unicodedata
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from rapidfuzz import fuzz

from pebblin_core.guards.common_words import is_common
from pebblin_core.guards.pii import CONTACT_KINDS
from pebblin_core.guards.places import PLACES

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


_FUNCTION_WORDS = frozenset("a an and at by de for from in of on or the to with".split())
"""Words that never start or end a run of a value's words: "the park" of "The Park Hotel"."""
_ABBREVIATIONS = frozenset("st dr mr mrs ms prof mt sr jr smt shri".split())
"""A full stop after one of these, or after an initial, does not end a sentence."""
_SENTENCE_END = frozenset("!?\n\u2026")
"""Marks that end a sentence; a full stop does too, bar the cases in `_ABBREVIATIONS`."""
_OPEN_QUOTES = frozenset("\"'\u201c\u2018\u00ab")
_APOSTROPHES = "'\u2019"


@dataclass(frozen=True)
class _Word:
    norm: str
    """Lower case, apostrophes dropped: "Zorvathi's" is "zorvathis"."""
    capital: bool
    """Written with a capital first letter."""
    initial: bool
    """First in its sentence: at the start, or after ".", "!", "?", a line break or an
    opening quote."""
    sentence: int


def _is_word_char(c: str) -> bool:
    # Marks too, so that Devanagari vowel signs stay inside their word.
    return c.isalnum() or c == "_" or c in _APOSTROPHES or unicodedata.category(c)[0] == "M"


def _spans(text: str):
    """(start, end) of each run of word characters."""
    start = None
    for i, c in enumerate(text):
        if _is_word_char(c):
            start = i if start is None else start
        elif start is not None:
            yield start, i
            start = None
    if start is not None:
        yield start, len(text)


def _words(text: str) -> list[_Word]:
    """The words of `text`, split on anything but letters, digits, marks, "_" and
    apostrophes, as `normalise` splits them, with where each sits in its sentence."""
    words: list[_Word] = []
    sentence, after = 0, 0
    for start, end in _spans(text):
        run = text[start:end]
        word = run.strip(_APOSTROPHES)  # a quote mark, not a possessive
        if not word:
            continue
        gap, after = text[after:start], end
        ends = any(c in _SENTENCE_END for c in gap) or (
            "." in gap and not (words and _abbreviation(words[-1].norm))
        )
        if words and ends:
            sentence += 1
        quoted = run[0] in _APOSTROPHES or any(c in _OPEN_QUOTES for c in gap)
        norm = word.lower().replace("'", "").replace("\u2019", "")
        words.append(_Word(norm, word[0].isupper(), not words or ends or quoted, sentence))
    return words


def _abbreviation(norm: str) -> bool:
    return norm in _ABBREVIATIONS or (len(norm) == 1 and norm.isalpha())


def _value_words(raw: str) -> list[str]:
    """The value's words, a possessive dropped: "St. Xavier's" is "st xavier"."""
    return [w.norm for w in _words(re.sub(r"['\u2019]s(?!\w)", "", raw))]


def _same(word: str, token: str) -> bool:
    """`word` is `token`, or `token` with a possessive or plural "s" ("'s" lost its
    apostrophe in `_words`)."""
    return word == token or word == token + "s"


def _run_at(line: list[_Word], start: int, tokens: list[str], one_sentence: bool) -> bool:
    if start + len(tokens) > len(line):
        return False
    words = line[start : start + len(tokens)]
    if one_sentence and words[0].sentence != words[-1].sentence:
        return False
    *head, last = tokens
    return all(w.norm == t for w, t in zip(words, head)) and _same(words[-1].norm, last)


def _has_run(line: list[_Word], tokens: list[str], one_sentence: bool = False) -> bool:
    return any(_run_at(line, i, tokens, one_sentence) for i in range(len(line)))


def _runs(tokens: list[str], own: set[str]):
    """Each run of two or more of the value's words in a row that says something: it
    neither starts nor ends with a function word, and holds a word of 3 characters or more
    that is not generic and not an own name ("Tata Consultancy", "Rose Garden", not "Pvt
    Ltd")."""
    for i in range(len(tokens)):
        for j in range(i + 1, len(tokens)):
            run = tokens[i : j + 1]
            if run[0] in _FUNCTION_WORDS or run[-1] in _FUNCTION_WORDS:
                continue
            if any(len(t) >= 3 and t not in _GENERIC and t not in own for t in run):
                yield run


def _distinctive(token: str, own: set[str]) -> bool:
    return (
        sum(c.isalpha() for c in token) >= _MIN_TOKEN_LETTERS
        and token not in _GENERIC
        and token not in own
    )


def _word_leaks(word: _Word, token: str) -> bool:
    """A distinctive word of the value, said: always when it is not an everyday word;
    otherwise only when capitalised mid-sentence ("works at Tata", not "Coffee first?")."""
    return not is_common(token) or (word.capital and not word.initial)


def _fuzzy(line: list[_Word], tokens: list[str], own: set[str], threshold: int) -> bool:
    """Nearly the value, word for word: the value against each window of the line's words
    of about as many words. Own names and words of 1 or 2 characters are left out of both,
    so "Asha K" is never compared with "Asha, kab milenge?". What is left must not be one
    everyday word: "Flat 4B" is not near every "flat"."""
    kept = [t for t in tokens if t not in own and len(t) > 2]
    value = " ".join(kept)
    if len(value) < _MIN_FUZZY_CHARS or (len(kept) == 1 and is_common(kept[0])):
        return False
    said = [
        w.norm for w in line if len(w.norm) > 2 and not any(_same(w.norm, o) for o in own)
    ]
    for size in {max(1, len(kept) - 1), len(kept), len(kept) + 1}:
        for i in range(len(said) - size + 1):
            if fuzz.ratio(value, " ".join(said[i : i + size])) >= threshold:
                return True
    return False


def leaks(
    text: str, never_share: Sequence[str], own_names: Iterable[str] = (), threshold: int = 90
) -> bool:
    """True when `text` holds a never-share value, or part of one (A31, A-I1, C1):

    1. the whole value, in any case, as whole words ("TCS", however short);
    2. two or more of the value's words in a row, in one sentence ("Tata Consultancy",
       "Hiranandani Park"), as long as the run says something (see `_runs`);
    3. one distinctive word of a value of several words: 4 letters or more, not a generic
       workplace or address word or a city, and never one of `own_names`. It counts when it
       is not an everyday word (`is_common`), in any case ("zorvathi"), or when it is
       written with a capital mid-sentence ("works at Tata"); "the park" and "Coffee
       first?" do not;
    4. nearly the value (fuzzy), word-aligned (see `_fuzzy`).

    Each word may carry a possessive or plural "s": "Zorvathi's", "TCS's", "Quillmark's".
    `own_names` are the first names the speaker may say, their own and their date's (A31c):
    a value made only of them is skipped. Without them, a first name is a leak.
    """
    line = _words(text)
    own = {token for name in own_names for token in _value_words(name)}
    for raw in never_share:
        tokens = _value_words(raw)
        if not tokens or all(t in own for t in tokens):
            continue
        if _has_run(line, tokens):
            return True
        # The value's words as written: "@tanvi_bakes" is one word, "asha.k99" too.
        if len(raw.split()) > 1:
            if any(_has_run(line, run, one_sentence=True) for run in _runs(tokens, own)):
                return True
            if any(
                _same(word.norm, token) and _word_leaks(word, token)
                for token in tokens
                if _distinctive(token, own)
                for word in line
            ):
                return True
        if _fuzzy(line, tokens, own, threshold):
            return True
    return False


def mask_never_share[T](
    text: str, never_share: list[str], placeholder: T, own_names: Iterable[str] = ()
) -> str | T:
    """`text`, or `placeholder` if it leaks a value of `never_share`: stored text checked
    again, at read time, against the never-share lists as they are now (item 9). Pass both
    people's lists, and the two first names as `own_names`."""
    return placeholder if leaks(text, never_share, own_names) else text
