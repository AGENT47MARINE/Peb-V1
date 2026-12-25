"""Find contact details, names and organisations in free text."""

import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pebblin_core.guards.common_words import is_common, is_hinglish
from pebblin_core.guards.home import HOME_NOUN, is_home, is_leisure
from pebblin_core.guards.places import PLACES
from pebblin_core.models import hub_cache, snapshot_dir

PiiKind = Literal["phone", "email", "handle", "url", "address", "person", "org"]
CONTACT_KINDS = frozenset({"phone", "email", "handle", "url", "address"})
GLINER_MODEL = "knowledgator/gliner-pii-base-v1.0"


@dataclass(frozen=True)
class PiiSpan:
    text: str
    kind: PiiKind
    start: int
    end: int
    self_ref: bool


_I_AM = r"(?:i'm|i am|im)"
# A name anywhere in the next 4 words is the writer's own.
_WINDOW_PHRASES = re.compile(
    rf"\b(?:i work (?:at|for)|i study at|{_I_AM} (?:currently )?(?:working (?:at|for)|studying at)"
    r"|my name is|my name's)\b",
    re.IGNORECASE,
)
# "my office at X" is about the writer; "my office friends love X" is not. So these need
# a linking word or mark before the name.
_MY_PLACE = re.compile(r"\bmy (?:office|company|college|workplace)\b", re.IGNORECASE)
_LINK = re.compile(r"^\s*[:,-]|'s\b|\b(?:is|was|at|in|called|named)\b", re.IGNORECASE)
# "I'm" opens all kinds of talk, so beyond the next word it needs "at", "from" or "with".
_BARE_I_AM = re.compile(rf"\b{_I_AM}\b", re.IGNORECASE)
_AT_FROM_WITH = re.compile(r"\b(?:at|from|with)\b", re.IGNORECASE)
_RIGHT_AFTER = re.compile(
    rf"""\b(?:{_I_AM}(?: (?:currently|now))?|call me)[\s,:"'-]*$""", re.IGNORECASE
)
# Dots that do not end a sentence: titles, "St." and initials.
_ABBREVIATION = re.compile(r"\b(?:(?i:st|dr|mr|mrs|ms|prof|mt|sr|jr|smt|shri)|[A-HJ-Z])\.")

# Where a sentence may end, with any closing quote, bracket or line break: "…", ";" and the
# Hindi danda too. A single full stop needs a space or the end after it, so "M.G. Road" and
# "b.co" hold none.
_SENTENCE_END = re.compile(r"""(?:[!?\n…;।]|\.{2,}|\.(?=[.!?"'”’)\]]*(?:\s|$)))[.!?"'”’)\]]*\n?""")

# A capital that ends its clause is no initial: "plan B. Call me", not "M. G. Road".
_LONE_CAPITAL = re.compile(r"(?<=[a-z] )[A-Z]\.(?!\s?[A-Z]\.)")


def sentence_ends(text: str, spans: list[tuple[int, int]]) -> list[int]:
    """Where each sentence of `text` ends. A mark inside one of `spans` ends none, nor does
    the stop of a title or an initial ("St. Mark's")."""
    short = {m.end() - 1 for m in _ABBREVIATION.finditer(text)}
    short -= {m.end() - 1 for m in _LONE_CAPITAL.finditer(text)}
    return [
        m.end()
        for m in _SENTENCE_END.finditer(text)
        if m.start() not in short and not any(a <= m.start() < b for a, b in spans)
    ]


def _words_after(pattern: re.Pattern, before: str):
    """The text between each match and the end, where no sentence ends in between."""
    for match in pattern.finditer(before):
        between = before[match.end() :]
        if not re.search(r"[.!?\n]", between):
            yield between


def _is_self_ref(text: str, start: int) -> bool:
    """True when the words before the span say that it is about the writer."""
    before = text[:start].replace("’", "'")  # phones type a curly apostrophe
    before = _ABBREVIATION.sub(lambda m: m[0][:-1], before)
    if _RIGHT_AFTER.search(before):
        return True
    if any(len(b.split()) < 4 for b in _words_after(_WINDOW_PHRASES, before)):
        return True
    if any(
        len(b.split()) < 4 and (not b.strip() or _LINK.search(b))
        for b in _words_after(_MY_PLACE, before)
    ):
        return True
    # One word more here: "I'm doing my MBA at X".
    return any(
        len(b.split()) <= 4 and _AT_FROM_WITH.search(b) for b in _words_after(_BARE_I_AM, before)
    )


def _span(text: str, kind: PiiKind, start: int, end: int) -> PiiSpan:
    return PiiSpan(text[start:end], kind, start, end, _is_self_ref(text, start))


def _dedupe(spans: list[PiiSpan]) -> list[PiiSpan]:
    """Drop repeats, and spans inside a contact span so a longer name never hides a contact."""
    kept: list[PiiSpan] = []
    for s in sorted(spans, key=lambda s: (s.start - s.end, s.kind not in CONTACT_KINDS)):
        if s not in kept and not any(
            k.kind in CONTACT_KINDS and k.start <= s.start and s.end <= k.end for k in kept
        ):
            kept.append(s)
    return sorted(kept, key=lambda s: s.start)


# An Indian PIN code: six digits, the first 1 to 8, optionally spaced "560 038".
_PIN = re.compile(r"(?<!\d)(?<!\d[.,])[1-8]\d{2}\s?\d{3}(?![.,]?\d)")
# The same six digits are often money or a count, so what comes before decides.
_SEP = r"[\s,:.(\-–—]"  # what people put between a place and its PIN
_PLACE = "|".join(sorted(PLACES, key=len, reverse=True))
# A state, "India" or a state code may follow the city: "Pune, India - 411038", "Noida, UP".
_PLACE_BEFORE = re.compile(
    rf"\b(?:{_PLACE})(?:{_SEP}+(?:{_PLACE}|india))*(?:{_SEP}+(?-i:[A-Z]{{2}}))?{_SEP}*$",
    re.IGNORECASE,
)
_LABEL_BEFORE = re.compile(
    rf"\b(?:pin\s?code|pin|zip|address)(?:\s+is)?{_SEP}*$", re.IGNORECASE
)
_CUE = (
    r"(?:road|rd|street|st|salai|\w*nagar|marg|colony|layout|sector|apartments|apts|society|lane"
    r"|cross|main|block|phase|extension|west|east|north|south|flat|house|plot|door)"
)
_HOUSE_NUMBER = r"(?:[A-Za-z]-?)?\d{1,5}[A-Za-z]?(?:[/-]\d+)?"
# Words that lead into an address without being part of it.
_NOT_A_NAME = r"(?:i|am|live|stay|on|at|in|is|my|to|near|the|of|from|and|address)"
# Where an address can begin: the earliest of these in the clause.
_ADDRESS_STARTS = [
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        # "12, ..." or "14 park street"
        rf"(?<![\w/]){_HOUSE_NUMBER}(?=\s*,|(?:\s+[\w']+){{0,2}}\s+{_CUE}\b)",
        rf"(?:\b(?:flat|house|plot|door)\s*(?:no\b\.?\s*)?#?|\bno\.|#)\s*{_HOUSE_NUMBER}",
        rf"(?:\b(?!{_NOT_A_NAME}\b)[\w'.]+\s+){{0,3}}\b{_CUE}\b",
    )
]
_HAS_CUE = re.compile(rf"\b{_CUE}\b|\bno\.|#", re.IGNORECASE)
# A locality that is not in the list: a cue word ("MG Road 560001"), a typical ending,
# or a capitalised name.
_LOCALITY_BEFORE = re.compile(
    rf"(?:\b(?i:{_CUE})(?:\s+\d{{1,3}})?"
    r"|\b\w{2,}(?i:pur|puram|pura|pally|palli|halli|abad|wadi|ganj|gunj|palya|pet|garh)"
    rf"|\b(?!(?:Rs|INR|Rupees)\b)[A-Z][a-z]+)(?:{_SEP}+[A-Z]{{2}})?{_SEP}*$"
)
# A full stop after "No", "St" or "Rd" does not end the clause.
_CLAUSE_END = re.compile(r"[!?\n]|(?<=[a-z0-9]{3})\.(?=\s)")


_ADDRESS_REACH = 120
"""How far before its PIN code an address may begin, in characters."""


def _addresses(text: str):
    """(start, end) of each address, found from its PIN code backwards. Only the last
    `_ADDRESS_REACH` characters are searched, so a long text costs no more per PIN."""
    for pin in _PIN.finditer(text):
        window = max(0, pin.start() - _ADDRESS_REACH)
        clause = window
        for stop in _CLAUSE_END.finditer(text, window, pin.start()):
            # The stop in "Pune. 411001" belongs to the address.
            if text[stop.end() : pin.start()].strip() or not _PLACE_BEFORE.search(
                text[window : stop.end()]
            ):
                clause = stop.end()
        before = text[clause : pin.start()]
        anchor = _PLACE_BEFORE.search(before) or _LABEL_BEFORE.search(before)
        if not anchor and _HAS_CUE.search(before):
            anchor = _LOCALITY_BEFORE.search(before)
        if anchor:
            starts = [m.start() for p in _ADDRESS_STARTS if (m := p.search(before))]
            end = pin.end()
            if before.rstrip().endswith("(") and text.startswith(")", end):
                end += 1
            yield clause + min([anchor.start(), *starts]), end


_DOT = r"(?:\s*[\[(]\s*dot\s*[\])]\s*|\s+dot\s+)"
_AT = r"(?:\s*[\[(]\s*at\s*[\])]\s*|\s+at\s+)"
_MAIL_HOSTS = (
    r"(?:gmail|googlemail|yahoo|ymail|outlook|hotmail|live|rediffmail|icloud|proton(?:mail)?)"
)
_MAIL_TLDS = r"(?:com|in|net|org|co|uk|me|io|edu|ac)"
_UPI = r"(?:ok\w+|ybl|paytm|upi|apl|ibl|axl)"
_TLDS = "com|in|me|io|co|org|net|app|ly|gg|ee"
# Between two groups of a phone number: up to three spaces, dashes, slashes or zero-width
# spaces, or dots, and brackets around a group: "98765 - 43210", "[98765] 43210". Not ". ",
# which ends a sentence. Matched on text whose dashes are all "-" (A3).
_GAP = r"[)\]]?(?:[\s/\u200b-]{1,3}|\.{1,3})?[(\[]?"
# A bracket that opens the number belongs to it only when it closes after the first group.
_OPEN = r"(?:[(\[](?=\+?\d+[)\]]))?"
# 91, 0091, 091 or 0 before an Indian mobile number.
_PHONE_PREFIX = rf"(?:(?:\+|00|0)?91{_GAP}|0)?"


def _last_group(digits: int) -> str:
    """The number's last group, with the bracket that closes it: "98765 (43210)"."""
    return rf"\d{{{digits}}}(?!\d)(?:(?<=[(\[]\d{{{digits}}})[)\]])?"


# A bare pair of numbers with a dash or slash between is a range, not a phone number, when both are
# round or a word for money or a count is beside it: "60000 - 75000", "65500-72500 steps".
_PAIR = re.compile(r"\d{5}\s?[-/]\s?\d{5}")
_ROUND = re.compile(r"\d{2}000\s?[-/]\s?\d{2}000")
_MONEY_BEFORE = re.compile(
    r"(?:\b(?:budget|salary|rs|inr)\b\.?|₹)(?:\s+(?:is|of|was))?[\s:]*$", re.IGNORECASE
)
_COUNT_AFTER = re.compile(
    r"\s*(?:₹|(?:budget|salary|rs|inr|lakhs?|k|people|steps|km)\b)", re.IGNORECASE
)


def _is_range(plain: str, start: int, end: int) -> bool:
    pair = plain[start:end]
    return bool(
        _PAIR.fullmatch(pair)
        and (
            _ROUND.fullmatch(pair)
            or _MONEY_BEFORE.search(plain[max(0, start - 20) : start])
            or _COUNT_AFTER.match(plain, end)
        )
    )


_DASHES = str.maketrans(
    dict.fromkeys("\u2010\u2011\u2012\u2013\u2014\u2015\u2212\ufe63\uff0d", "-")
)
"""Hyphens, the figure, en and em dashes, the bar and the minus sign, one character for
one, so positions stay the same."""

_PATTERNS: list[tuple[PiiKind, re.Pattern]] = [
    ("email", re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")),
    # A UPI id ("asha@okaxis") or a mail host with no ending ("asha@gmail").
    ("email", re.compile(rf"(?i:[\w.+-]+@(?:{_UPI}|{_MAIL_HOSTS}))\b(?!\.\w)")),
    ("handle", re.compile(r"(?<![\w.@])@\w(?:[\w.]*\w)")),
    ("url", re.compile(r"(?i:https?://|www\.)\S*[\w/]")),
    (
        "url",  # a bare domain; the lower-case ending keeps "chai.Indeed" out
        re.compile(rf"(?<![\w.@-])(?:[A-Za-z0-9-]+\.)+(?:{_TLDS})\b(?:/\S*[\w/])?"),
    ),
    # Any case when a path follows: "Instagram.Com/asha".
    ("url", re.compile(rf"(?<![\w.@-])(?:[A-Za-z0-9-]+\.)+(?i:{_TLDS})/\S*[\w/]")),
]
_PHONES = [
    re.compile(rf"(?<!\d){_OPEN}{_PHONE_PREFIX}[6-9]\d{{4}}{_GAP}{_last_group(5)}"),
    re.compile(rf"(?<!\d){_OPEN}{_PHONE_PREFIX}[6-9]\d{{2}}{_GAP}\d{{3}}{_GAP}{_last_group(4)}"),
    re.compile(rf"{_OPEN}\+[1-9](?:{_GAP}\d){{7,14}}(?!\d)"),
    # Eight or more single digits: "9 8 7 6 5 4 3 2 1 0" (A3).
    re.compile(r"(?<!\d)\d(?:[\s.,/\u200b-]{1,3}\d){7,}(?!\d)"),
]

# A phone number in words, or in words and digits (A3).
_DIGIT_WORD = (
    r"(?:zero|oh?|one|two|three|four|five|six|seven|eight|nine"
    r"|sh?unya|ek|do|teen|tin|chaa?r|paa?nch|chh?eh?|saa?t|aath|nau)"
)
_NUMBER_TOKEN = rf"(?:(?:double|triple)[\s-]+(?:{_DIGIT_WORD}|\d)|{_DIGIT_WORD}|\d+)\b"
# Between two of them: "nine, eight", "nine... eight", "six and five".
_NUMBER_GAP = r"(?:(?:\.{3}|…)\s?|[\s.,/\u200b-]{1,3})(?:and\s+)?"
_NUMBER_RUN = re.compile(
    rf"(?<!\w){_NUMBER_TOKEN}(?:{_NUMBER_GAP}{_NUMBER_TOKEN})+", re.IGNORECASE
)
_NUMBER_TOKENS = re.compile(rf"(?<!\w){_NUMBER_TOKEN}", re.IGNORECASE)
_ENGLISH_TOO = frozenset({"o", "oh", "do", "teen", "tin", "char", "che", "sat"})
"""Digit words that beside digits are likelier to be something else: "I do 2019 2020"."""
_LIST_OF_TENS = re.compile(r"(?<!\d)\d\d\s*,\s*\d\d(?!\d)")
_MIN_PHONE_DIGITS = 8


def _spoken(token: str) -> int:
    """How many digits a word stands for: "double seven" for two."""
    return {"dou": 2, "tri": 3}.get(token[:3].casefold(), 1)


def _spoken_phones(plain: str):
    """(start, end) of each run of digit words, "double" and "triple" counted, that makes
    eight digits or more. Digits in the run count too, beside two words or more: with one
    word they are ordinary talk ("2019, 2020, one of them", "Squats 10 12 15 20 three times"),
    and so is a list of two-digit numbers ("10, 12, 15"). A full number written in digits is
    left to `_PHONES` ("98765 43210 one time")."""
    for run in _NUMBER_RUN.finditer(plain):
        tokens = [m[0].casefold() for m in _NUMBER_TOKENS.finditer(run[0])]
        groups = [t for t in tokens if t.isdigit()]
        words = [t for t in tokens if not t.isdigit()]
        written = sum(map(len, groups))
        spoken = sum(map(_spoken, words))
        if not words or written + spoken < _MIN_PHONE_DIGITS:
            continue
        if spoken < _MIN_PHONE_DIGITS and any(p.search(run[0]) for p in _PHONES):
            continue
        if groups and spoken < _MIN_PHONE_DIGITS and (
            sum(1 if _spoken(w) == 1 else 2 for w in words) < 2  # "triple nine 8765432"
            or all(w in _ENGLISH_TOO for w in words)
            or _LIST_OF_TENS.search(run[0])
        ):
            continue
        if not _counts_up(run[0]):
            yield run.span()


_WORD_DIGITS = {
    word: digit
    for digit, words in enumerate(
        ["zero o oh shunya sunya", "one ek", "two do", "three teen tin", "four char chaar",
         "five panch paanch", "six che chhe cheh chheh", "seven saat sat", "eight aath",
         "nine nau"]
    )
    for word in words.split()
}


def _counts_up(run: str) -> bool:
    """"Ek do teen char paanch chhe saat aath", or "one two three four" twice, is counting and
    no phone number (D4). Counting down is not excused: "9876543210" does."""
    digits = [int(c) for c in phone_digits(run) if c.isdecimal()]
    return digits[:2] == [1, 2] and all(b in (a + 1, 1) for a, b in zip(digits, digits[1:]))


def _token_digits(token: str) -> str:
    """The digits of one number token: "9" of "nine", "77" of "double seven"."""
    last = re.split(r"[\s-]+", token)[-1].casefold()
    return str(_WORD_DIGITS.get(last, last)) * _spoken(token)


def said_digits(text: str) -> list[str]:
    """All digits of `text` in a row, written or in words, whatever stands between them. Twice:
    with the words that are likelier something else ("do", "oh"), and without (D5)."""
    plain = _ascii_digits(text).translate(_DASHES)
    tokens = [m[0] for m in _NUMBER_TOKENS.finditer(plain)]
    return [
        "".join(map(_token_digits, tokens)),
        "".join(_token_digits(t) for t in tokens if t.casefold() not in _ENGLISH_TOO),
    ]


def phone_digits(text: str) -> str:
    """A phone number written in words as its digits: "nau aath" is "98". Anything else, as
    it is. On the never-share list, the words would withhold everyday talk (C5)."""
    plain = _ascii_digits(text).translate(_DASHES)
    if not any(c.isalpha() for c in plain) or not _NUMBER_RUN.fullmatch(plain):
        return text
    return "".join(_token_digits(m[0]) for m in _NUMBER_TOKENS.finditer(plain))


# Emails with " at " for "@" (C3). The local part must not be an everyday word, and the
# host must be a mail provider or hold a spelled-out "dot".
# "karan dot mehta at gmail dot com", "neha [at] gmail [dot] com"
_SPELLED_OUT = re.compile(
    rf"(?i:(?P<local>[\w+-]+(?:{_DOT}[\w+-]+|\.[\w+-]+)*){_AT}[\w-]+(?:{_DOT}[\w-]+)*"
    rf"{_DOT}{_MAIL_TLDS})\b"
)
# "ravi at gmail.com"; not "Meet me at live.music"
_AT_HOST = re.compile(rf"(?i:(?P<local>[\w.+-]+){_AT}{_MAIL_HOSTS}(?:\.{_MAIL_TLDS})+)\b")
_SPELLED_EMAILS = [_SPELLED_OUT, _AT_HOST]
_MIN_AT_HOST_LETTERS = 4
"""Letters the mail name of "ravi at gmail.com" needs when it has no digit, "_" or ".":
not "My brother is at Yahoo.com" or "Dad was at Hotmail.com" (D6)."""
_NOT_LOCAL = frozenset("i me us him her them you it".split())
"""Short words that are no mail name: "write to me at gmail dot com"."""
# A mail provider's own site names nobody: "I work at Outlook.com".
_PROVIDER_SITE = re.compile(rf"(?i:{_MAIL_HOSTS}(?:\.{_MAIL_TLDS})+)")


def _spelled_emails(text: str):
    """(start, end) of each email written with " at ", where the part before "at" is not
    one everyday word ("I work at Outlook.com")."""
    for pattern in _SPELLED_EMAILS:
        pos = 0
        while m := pattern.search(text, pos):
            local = m["local"]
            letters = sum(c.isalpha() for c in local)
            short = pattern is _AT_HOST and not (
                re.search(r"[\d_.]", local) or letters >= _MIN_AT_HOST_LETTERS
            )
            if is_common(local) or local.casefold() in _NOT_LOCAL or short:
                pos = m.end("local")  # an email may still start after it
                continue
            yield m.start(), m.end()
            pos = m.end()


# A handle with no "@", after the name of where it lives: "insta: tanvi_bakes".
_HANDLE_AFTER_PLATFORM = re.compile(
    r"(?P<platform>(?i:\b(?:insta(?:gram)?|ig|snap(?:chat)?|twitter|x|telegram|tg|fb|facebook"
    r"|linkedin)\b))"
    r"(?P<link>(?:\s*(?:(?i:\b(?:id|handle|pe|par|is)\b)|[:=-]))*)\s*"
    r"(?P<handle>[A-Za-z_][A-Za-z0-9_.]{1,28}[A-Za-z0-9_])(?![\w@])"
)
_STRONG_LINK = re.compile(r"(?i:\b(?:id|handle)\b)|[:-]")
"""What names a handle outright: "insta: tanvibakes", "twitter handle rohanwrites". "is",
"pe", "par", "=" and nothing are weak: "insta pe kuch bhi", "my insta is private"."""
_MARK = re.compile(r"[\d_.]")
_INITIALS = re.compile(r"(?:[A-Za-z]\.)+[A-Za-z]")
"""Dotted initials hold a "." but are no handle: "Twitter a.k.a. X", "ig e.g. reels"."""
_MIN_PLAIN_HANDLE = 4
"""Letters a handle with no digit, "_" or "." needs: not "Insta: fun", "X-Men", "IG - gym"."""
_NOT_HANDLES = frozenset(
    "the and for not off too also only just mostly private public dead inactive deleted "
    "same here there below above pics photos reels stories posts account profile link bio "
    "none nothing mine please pls dm message msg "
    # A platform's own name, and replies: "Snap: snapchat streaks", "fb: nope".
    "insta instagram snap snapchat twitter telegram facebook linkedin whatsapp "
    "nope nah yep yup haha hehe lmao rofl hmm hmmm".split()
)


def _handles_after_platforms(text: str):
    """(start, end) of each handle named after its platform (D1, D2). A handle starts with a
    letter or "_" and holds a letter, so "ig 5pm", "1920 x 1080" and "Gen X 90s" name none.

    - One with a digit, "_" or "." counts after any connector or none: "IG asha_k99",
      "my x is asha_k99", "ig pe asha_k99". Dotted initials ("a.k.a.") do not.
    - One of letters only counts only after ":", "-", "id" or "handle", and only when it has
      4 letters or more and is neither an everyday English word ("Insta: love it") nor
      Hinglish ("Insta: kuch bhi"), nor one of a few words about the account."""
    for m in _HANDLE_AFTER_PLATFORM.finditer(text):
        handle = m["handle"]
        if handle.casefold() in _NOT_HANDLES or not any(c.isalpha() for c in handle):
            continue
        if _MARK.search(handle):
            if not _INITIALS.fullmatch(handle):
                yield m.start("handle"), m.end("handle")
        elif (
            _STRONG_LINK.search(m["link"])
            and len(handle) >= _MIN_PLAIN_HANDLE
            and not is_common(handle)
            and not is_hinglish(handle)
        ):
            yield m.start("handle"), m.end("handle")


def _ascii_digits(text: str) -> str:
    """`text` with Devanagari and other non-ASCII decimal digits as ASCII ones, one
    character for one, so positions stay the same."""
    return "".join(
        str(unicodedata.decimal(c)) if c.isdecimal() and not c.isascii() else c for c in text
    )


class RegexPiiDetector:
    def find(self, text: str) -> list[PiiSpan]:
        plain = _ascii_digits(text)  # matched on; the spans keep the text as written
        spans = [
            _span(text, kind, m.start(), m.end())
            for kind, pattern in _PATTERNS
            for m in pattern.finditer(plain)
            if not (kind == "url" and _PROVIDER_SITE.fullmatch(m[0]))
        ]
        dashed = plain.translate(_DASHES)
        spans += [
            _span(text, "phone", *m.span())
            for p in _PHONES
            for m in p.finditer(dashed)
            if not _is_range(dashed, *m.span()) and not _counts_up(m[0])
        ]
        spans += [_span(text, "phone", *where) for where in _spoken_phones(dashed)]
        spans += [_span(text, "email", *where) for where in _spelled_emails(plain)]
        spans += [_span(text, "handle", *where) for where in _handles_after_platforms(plain)]
        spans += [_span(text, "address", start, end) for start, end in _addresses(plain)]
        spans += [_span(text, "address", *where) for where in _home_streets(plain)]
        return _dedupe(spans)


_PRESIDIO_KINDS: dict[str, PiiKind] = {
    "PERSON": "person",
    "ORGANIZATION": "org",
    "PHONE_NUMBER": "phone",
}
_GLINER_KINDS: dict[str, PiiKind] = {
    "person": "person",
    "organization": "org",
    "street address": "address",
}


# Digits that number a street or measure it, not a house: "5th Avenue", "100 Feet Road".
_STREET_NUMBER = re.compile(r"\b\d+\s*(?:st|nd|rd|th|feet|foot|ft)\b", re.IGNORECASE)


def _is_address(text: str, start: int, end: int) -> bool:
    """Whether a street the model calls an address is one: unless its sentence tells of leisure
    ("Sunset at Carter Road") and nothing says that the writer lives there. No list of home words
    is ever full, so a street with neither is cut (F1). A city alone is no address."""
    street = text[start:end]
    if any(c.isdigit() for c in _STREET_NUMBER.sub("", street)):
        return True
    ends = sentence_ends(text, [(start, end)])
    return street.strip().casefold() not in PLACES and (
        is_home(text, start, end, ends) or not is_leisure(text, start, end, ends)
    )


_STREET_WORD = (
    r"(?:road|rd|street|lane|marg|gali|gully|nagar|colony|society|apartments?|apts?|chowk|avenue"
    r"|ave|drive|layout|enclave|residency|residences|heights|towers?|gardens|vihar|salai|circle"
    r"|\w{3,}nagar)"
)
_STREET = re.compile(
    # "12th Main", "Koramangala 5th Block", "Sector 62"
    r"\b(?:(?-i:[A-Z][a-z]+)\s+)?\d+\s*(?:st|nd|rd|th)\s+(?:main|cross|block|phase|avenue|lane|street|road)\b"
    r"|\b\d+\s*(?:feet|foot|ft)\s+(?:road|rd)\b|\b(?:sector|block|phase|lane)[\s-]*\d+\b"
    # "Carter Road", "Sea View Apartments", "Shivajinagar"
    rf"|\b(?P<name>(?:[\w.'\u2019]+\s+){{1,4}}){_STREET_WORD}\b|\b\w{{3,}}nagar\b",
    re.IGNORECASE,
)


_ARTICLES = frozenset("a an the my our your his her their this that same".split())
_NOT_IN_A_STREET = _ARTICLES | frozenset(
    "i we you is are was on at in near off by to of from and or but with for it its it's i'm "
    "live living stay staying where opposite behind beside next main hum pe par".split()
)
"""Words that lead into a street's name without being part of it."""


def _street_name(before: str) -> int | None:
    """Where the name in the words `before` a street word starts, or None. After an article a
    name needs a capital: "on hill road" names a street, "on a leafy road" does not."""
    words = list(re.finditer(r"\S+", before))
    start = None
    while words:
        word = words[-1][0].casefold().replace("\u2019", "'")
        if len(word) > 3 and word.endswith("."):  # a sentence ends here, and no "St."
            break
        if word in _NOT_IN_A_STREET or is_hinglish(word) or HOME_NOUN.fullmatch(word):
            break
        start = words.pop().start()
    after_article = bool(words) and words[-1][0].casefold() in _ARTICLES
    if start is None or (after_article and not before[start].isupper()):
        return None
    capital = re.compile(r"\b[A-Z\d]").search(before, start)  # "beats Church Street"
    return capital.start() if capital else start


_PLACE_WORD_BEFORE = re.compile(r"\b(?:on|at|near|in|off)\s+(?:the\s+)?$", re.IGNORECASE)
_PLACE_WORD_AFTER = re.compile(
    r"(?:,\s*\w+)?\s+(?:pe|par|mein|ke\s+paas)\b", re.IGNORECASE  # "Hill Road, Bandra mein"
)


def _home_streets(text: str):
    """(start, end) of each street that is the writer's home. The models often take the road
    of "mera ghar Carter Road mein hai" for a person, or miss it, so a rule names it too (D1).
    It cuts nothing on its own: `is_home` decides, and a word for a place must touch the street, so
    that "my room has an Abbey Road poster" names none (F1)."""
    for m in _STREET.finditer(text):
        start = m.start()
        if m["name"]:
            # One word more than the name may hold shows an article before it.
            name = _street_name(m["name"])
            if name is None:
                continue
            start += name
        end = m.end()
        if not (_PLACE_WORD_BEFORE.search(text[:start]) or _PLACE_WORD_AFTER.match(text, end)):
            continue
        if is_home(text, start, end, sentence_ends(text, [(start, end)])):
            yield start, end


def _load_analyzer():
    from presidio_analyzer import AnalyzerEngine
    from presidio_analyzer.nlp_engine import NlpEngineProvider

    engine = NlpEngineProvider(
        nlp_configuration={
            "nlp_engine_name": "spacy",
            "models": [{"lang_code": "en", "model_name": "en_core_web_sm"}],
            "ner_model_configuration": {
                # Presidio ignores spaCy's ORG unless it is mapped here.
                "model_to_presidio_entity_mapping": {"PERSON": "PERSON", "ORG": "ORGANIZATION"},
                "labels_to_ignore": [
                    "CARDINAL", "DATE", "EVENT", "FAC", "GPE", "LANGUAGE", "LAW", "LOC", "MONEY",
                    "NORP", "ORDINAL", "PERCENT", "PRODUCT", "QUANTITY", "TIME", "WORK_OF_ART",
                ],
            },
        }
    ).create_engine()
    return AnalyzerEngine(nlp_engine=engine, supported_languages=["en"])


def _load_gliner(device: str, data_dir: Path | None = None):
    """GLiNER from the folder of its pinned snapshot. Given the model id, GLiNER would ask
    the Hub for the whole repo, with 1.2 GB of unused ONNX weights."""
    from gliner import GLiNER

    path = snapshot_dir(GLINER_MODEL, hub_cache(data_dir))
    return GLiNER.from_pretrained(str(path), local_files_only=True, map_location=device)


class MlPiiDetector:
    """Presidio plus GLiNER. `analyzer` and `gliner` replace the loaded models in tests.
    GLiNER loads from `<data_dir>/models/hub`, or with no `data_dir` from `HF_HOME`."""

    def __init__(
        self, device: str = "cpu", *, analyzer=None, gliner=None, data_dir: Path | None = None
    ):
        self._analyzer = analyzer or _load_analyzer()
        self._gliner = gliner or _load_gliner(device, data_dir)

    def find(self, text: str) -> list[PiiSpan]:
        # Email and URL recognisers are left out: regex covers them, and Presidio's
        # email check downloads a domain list from the internet.
        results = self._analyzer.analyze(text=text, language="en", entities=list(_PRESIDIO_KINDS))
        spans = [_span(text, _PRESIDIO_KINDS[r.entity_type], r.start, r.end) for r in results]
        spans += [
            _span(text, _GLINER_KINDS[e["label"]], e["start"], e["end"])
            for e in self._gliner.predict_entities(text, list(_GLINER_KINDS))
            if _GLINER_KINDS[e["label"]] != "address" or _is_address(text, e["start"], e["end"])
        ]
        return _dedupe([s for s in spans if s.kind != "phone" or not _counts_up(s.text)])


class CompositePiiDetector:
    def __init__(self, *detectors):
        self._detectors = detectors

    def find(self, text: str) -> list[PiiSpan]:
        return _dedupe([s for d in self._detectors for s in d.find(text)])
