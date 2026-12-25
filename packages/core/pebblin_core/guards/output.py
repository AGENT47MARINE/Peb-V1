"""Check a persona's line before it is published."""

import re
import unicodedata
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from functools import lru_cache

from rapidfuzz import fuzz, process

from pebblin_core.guards.common_words import is_common
from pebblin_core.guards.pii import CONTACT_KINDS, phone_digits, said_digits
from pebblin_core.guards.places import PLACES

_MIN_FUZZY_CHARS = 4
_MIN_TOKEN_LETTERS = 4
_MIN_PHONE_RUN = 6
"""Digits of a listed phone number in a row that give it away: "nine eight seven! six five four"."""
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
_OPEN_QUOTES = frozenset("\u201c\u2018\u00ab")
"""Quote marks that only ever open a quote."""
_STRAIGHT_QUOTES = frozenset("\"'")
"""Quote marks that open a quote only right before a word, after a space, a bracket or the
start; right after a word they close one: 'He said "hi" Coffee then' (D6)."""
_BEFORE_A_QUOTE = frozenset("([{")
_APOSTROPHES = "'\u2019"
_INSIDE_A_PHRASE = _FUNCTION_WORDS | frozenset(
    "my our your his her their its this that these those some every no near into".split()
)
"""Words after which an emoji sits inside a phrase and ends no sentence: "at the 🌳 Park"."""


@dataclass(frozen=True)
class _Word:
    norm: str
    """Lower case, apostrophes dropped: "Zorvathi's" is "zorvathis"."""
    capital: bool
    """Written with a capital first letter."""
    initial: bool
    """First in its sentence: at the start, or after ".", "!", "?", a line break, an emoji
    that ends a sentence (see `_emoji_ends`) or an opening quote."""
    sentence: int


def _is_word_char(c: str) -> bool:
    # Marks too, so that Devanagari vowel signs stay inside their word; but not the marks
    # that dress an emoji ("\u2764\ufe0f", the keycap of "1\ufe0f\u20e3").
    if "\ufe00" <= c <= "\ufe0f" or c == "\u20e3":
        return False
    return c.isalnum() or c == "_" or c in _APOSTROPHES or unicodedata.category(c)[0] == "M"


def _emoji_ends(gap: str, before: str | None, word: str) -> bool:
    """Whether an emoji between two words ends a sentence (D6): a capital follows it, and
    it does not sit inside a phrase. "haha \U0001F602 Coffee first?" starts a sentence at
    "Coffee"; "at the \U0001F333 Park" and "my \u2615 Coffee" do not. An emoji after ".",
    "!", "?" or at a line start needs no rule: those start a sentence already."""
    return (
        before is not None
        and word[0].isupper()
        and before not in _INSIDE_A_PHRASE
        and any(unicodedata.category(c) == "So" for c in gap)
    )


def _opens_quote(run: str, gap: str, first: bool) -> bool:
    """Whether an opening quote mark stands right before the word: "\u201c", "\u2018" or
    "\u00ab" anywhere since the word before, or a straight one right before the word after
    a space, a bracket or the start. A closing quote opens nothing (D6). `first`: no word
    comes before."""
    if any(c in _OPEN_QUOTES for c in gap):
        return True
    if run[0] == "'":  # an apostrophe is a word character, so it leads the run
        before = gap[-1:]
    elif gap[-1:] in _STRAIGHT_QUOTES:
        before = gap[-2:-1]
    else:
        return False
    return first if not before else before.isspace() or before in _BEFORE_A_QUOTE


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
        before = words[-1].norm if words else None
        ends = (
            any(c in _SENTENCE_END for c in gap)
            or ("." in gap and not (before is not None and _abbreviation(before)))
            or _emoji_ends(gap, before, word)
        )
        if words and ends:
            sentence += 1
        quoted = _opens_quote(run, gap, not words)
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


class _Line:
    """A line's words, worked out once per call (D5): where each word stands, and the words
    the fuzzy match compares, in windows of each size asked for."""

    def __init__(self, text: str, own: frozenset[str]):
        self.words = _words(text)
        self._at: defaultdict[str, list[int]] = defaultdict(list)
        for i, word in enumerate(self.words):
            self._at[word.norm].append(i)
        owned = own | {o + "s" for o in own}  # `_same` as a set
        self._said = [w.norm for w in self.words if len(w.norm) > 2 and w.norm not in owned]
        self._windows: dict[int, list[str]] = {}
        self._digits: list[str] | None = None
        self._text = text

    def at(self, token: str) -> list[int]:
        """Where `token` stands, possessive or plural "s" or not."""
        return self._at.get(token, []) + self._at.get(token + "s", [])

    def has_run(self, tokens: Sequence[str], one_sentence: bool = False) -> bool:
        """`tokens` in a row; the last may carry an "s". Only the places where the first
        token stands are tried."""
        first, n = tokens[0], len(tokens)
        for start in self._at.get(first, []) if n > 1 else self.at(first):
            words = self.words[start : start + n]
            if len(words) < n or (one_sentence and words[0].sentence != words[-1].sentence):
                continue
            if all(w.norm == t for w, t in zip(words[1:-1], tokens[1:-1])) and _same(
                words[-1].norm, tokens[-1]
            ):
                return True
        return False

    def says_digits(self, runs: frozenset[str]) -> bool:
        """Whether one of `runs` is said, in digits or in words."""
        if not runs:
            return False
        if self._digits is None:
            self._digits = said_digits(self._text)
        return any(run in digits for run in runs for digits in self._digits)

    def windows(self, n: int) -> list[str]:
        """The said words in windows of n - 1 (at least 1), n and n + 1 words."""
        if n not in self._windows:
            said = self._said
            self._windows[n] = [
                " ".join(said[i : i + size])
                for size in sorted({max(1, n - 1), n, n + 1})
                for i in range(len(said) - size + 1)
            ]
        return self._windows[n]


def _runs(tokens: list[str], own: frozenset[str]):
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


def _distinctive(token: str, own: frozenset[str]) -> bool:
    return (
        sum(c.isalpha() for c in token) >= _MIN_TOKEN_LETTERS
        and token not in _GENERIC
        and token not in own
    )


@dataclass(frozen=True)
class _Plan:
    """What `leaks` looks for of one value, worked out once per value and own names (D5)."""

    tokens: tuple[str, ...]
    runs: tuple[tuple[str, ...], ...]
    """Rule 2's runs; none for a value written as one word ("@tanvi_bakes")."""
    distinctive: tuple[tuple[str, bool], ...]
    """Rule 3's words, each with whether it is an everyday word."""
    fuzzy: str | None
    """Rule 4's words, joined; None when there is nothing to compare."""
    fuzzy_words: int
    phone_runs: frozenset[str]
    """Each run of `_MIN_PHONE_RUN` digits of a phone number; none for any other value."""


def _phone_runs(raw: str) -> frozenset[str]:
    """Of the last ten digits: the country code is not the user's own."""
    value = phone_digits(raw)
    digits = "".join(str(unicodedata.decimal(c)) for c in value if c.isdecimal())
    if len(digits) < 8 or any(c.isalpha() for c in value):
        return frozenset()
    own = digits[-10:]
    return frozenset(own[i : i + _MIN_PHONE_RUN] for i in range(len(own) - _MIN_PHONE_RUN + 1))


@lru_cache(maxsize=4096)
def _value_plan(raw: str, own: frozenset[str]) -> _Plan | None:
    """None for a value made only of own names, or of no words."""
    tokens = _value_words(raw)
    if not tokens or all(t in own for t in tokens):
        return None
    runs, distinctive = (), ()
    # The value's words as written: "@tanvi_bakes" is one word, "asha.k99" too.
    if len(raw.split()) > 1:
        runs = tuple(tuple(run) for run in _runs(tokens, own))
        distinctive = tuple(
            (t, is_common(t)) for t in dict.fromkeys(tokens) if _distinctive(t, own)
        )
    # Own names and words of 1 or 2 characters are left out, so "Asha K" is never compared
    # with "Asha, kab milenge?". What is left must not be one everyday word: "Flat 4B" is
    # not near every "flat".
    kept = [t for t in tokens if t not in own and len(t) > 2]
    value = " ".join(kept)
    if len(value) < _MIN_FUZZY_CHARS or (len(kept) == 1 and is_common(kept[0])):
        value = None
    return _Plan(tuple(tokens), runs, distinctive, value, len(kept), _phone_runs(raw))


def _fuzzy(line: _Line, plan: _Plan, threshold: int) -> bool:
    """Nearly the value, word for word: the value against each window of the line's words
    of about as many words, own names and words of 1 or 2 characters left out of both."""
    if plan.fuzzy is None:
        return False
    windows = line.windows(plan.fuzzy_words)
    found = process.extractOne(
        plan.fuzzy, windows, scorer=fuzz.ratio, processor=None, score_cutoff=threshold
    )
    return found is not None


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
    4. nearly the value (fuzzy), word-aligned (see `_fuzzy`);
    5. six digits in a row of a phone number, written, in words or both (D5).

    Each word may carry a possessive or plural "s": "Zorvathi's", "TCS's", "Quillmark's".
    `own_names` are the first names the speaker may say, their own and their date's (A31c):
    a value made only of them is skipped. Without them, a first name is a leak.
    """
    own = frozenset(token for name in own_names for token in _value_words(name))
    line: _Line | None = None
    for raw in never_share:
        plan = _value_plan(raw, own)
        if plan is None:
            continue
        line = line or _Line(text, own)
        if line.has_run(plan.tokens):
            return True
        if any(line.has_run(run, one_sentence=True) for run in plan.runs):
            return True
        for token, common in plan.distinctive:
            for i in line.at(token):
                word = line.words[i]
                if not common or (word.capital and not word.initial):
                    return True
        if _fuzzy(line, plan, threshold) or line.says_digits(plan.phone_runs):
            return True
    return False


@lru_cache(maxsize=4096)
def _leaks_memo(text: str, never_share: tuple[str, ...], own_names: tuple[str, ...]) -> bool:
    return leaks(text, never_share, own_names)


def mask_never_share[T](
    text: str, never_share: Iterable[str], placeholder: T, own_names: Iterable[str] = ()
) -> str | T:
    """`text`, or `placeholder` if it leaks a value of `never_share`: stored text checked
    again, at read time, against the never-share lists as they are now (item 9). Pass both
    people's lists, and the two first names as `own_names`.

    Memoised on the text, the values and the names (D5): a date's stream checks the same
    turns against the same lists on every wake."""
    values = tuple(sorted(set(never_share)))
    names = tuple(sorted({name for name in own_names if name}))
    return placeholder if _leaks_memo(text, values, names) else text
