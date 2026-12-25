"""The editor: a short date's trailer, a premiere's review, and the hidden signals.
Worker-side only: it calls the language model.

The model sees the two people only as "A" and "B": their first names are masked in the
cards and in the lines, and put back into what it writes afterwards. It never sees an
inner thought or a withheld line, and everything it writes or quotes passes the same
output checks as a date turn."""

import re
from dataclasses import dataclass
from functools import cache

import spacy
from pydantic import BaseModel

# The output models live in a light module the API may import (A33); re-exported here.
from pebblin_core.dates.editor_models import (
    ICEBREAKER_MAX,
    InventedFact,
    PremiereReview,
    Quote,
    Signals,
    Trailer,
    TrailerResult,
)
from pebblin_core.dates.engine import StoredTurn, TurnGuards
from pebblin_core.guards.injection import INJECTION_THRESHOLD
from pebblin_core.guards.similarity import normalise
from pebblin_core.guards.toxicity import TOXICITY_THRESHOLD
from pebblin_core.llm.types import LLM, Message, Role
from pebblin_core.persona.card import DateCard

WITHHELD = "[message withheld]"
FALLBACK_ICEBREAKER = "Hi! What did you make of our agents' date?"
FALLBACK_ASK = "What would you like to ask each other that your agents didn't?"
_NOTHING_SHARED = "Take a look at what they said."
_MIN_QUOTE_WORDS = 2
"""A one-word "quote" is a substring of almost any line, so it proves nothing."""
_BANNED = re.compile(r"compatible|perfect|soulmate|%|\d", re.IGNORECASE)
"""Never in why_click: verdicts and numbers."""
_VERDICT = re.compile(
    r"compatib|soulmate|%|\bpercent|perfect match|\bspark(?:s|ed|ing|y)?\b|\bchemistr(?:y|ies)\b"
    r"|instant connection"
    r"|meant to be|made for each other",
    re.IGNORECASE,
)
"""A verdict on the match: never in any editor text (A-I6)."""
_APP_WORDS = re.compile(
    r"\b(?:their|his|her|the|your|my|both)\s+(?:date\s+)?cards?\b"
    r"|\b\w+['’]s\s+(?:date\s+)?cards?\b"  # "Meera's card"
    r"|\bprofiles?\b"
    r"|\bthe\s+app\b"
    r"|\bmentioned\s+on\b"
    r"|\bon\s+(?:the\s+)?cards?\b",
    re.IGNORECASE,
)
"""worth_knowing is about the date, never about what the app shows (A-I6): talk of the
card, the profile or the app is refused, but not the words as ordinary words, so "card
games" and "an app developer" pass (FW-A concern 5)."""


# --- model output ---


class TrailerDraft(BaseModel):
    """What the model returns for a short date, written about "A" and "B". Flags come
    first, so the model decides what is invented before it picks lines."""

    flags: list[InventedFact]
    best_lines: list[Quote]
    why_click: str
    worth_knowing: str | None
    icebreaker: str
    signals: Signals


class ReviewDraft(BaseModel):
    """What the model returns for a premiere, written about "A" and "B"."""

    flags: list[InventedFact]
    default_moments: list[int]
    ask_in_person: str
    signals: Signals


# --- prompts ---

_SEES = """\
You are the editor of a dating app. Two people's AI agents went on a date for them; each \
agent spoke only from its person's card. Call the two people A and B, and nothing else. \
Never start a sentence with the article "A": in your writing, A always means person A. \
Lines shown as [message withheld] are hidden from you; never quote or pick them."""

_FLAGS = """\
- flags: every line where an agent states a fact about its own person that their card \
doesn't support. Give the turn number, the speaker ("a" for A, "b" for B) and the claim in a \
few words. Empty if there are none."""

_SIGNALS = """\
- signals: whole numbers from 1 to 5. reciprocity: questions and follow-ups both ways. \
shared_ground: what they really have in common. humour_fit: whether their humour lands with \
each other. friction_handled: how they handle a difference or an awkward moment."""

_TRAILER_TASK = f"""\
{_SEES}

Write the trailer that A and B will both read, and rate the date. Reply in JSON with:
{_FLAGS}
- best_lines: the 3 best lines (fewer if the date has fewer good lines). Each has the turn \
number, the speaker, and text copied word for word from that line; part of a line is fine. \
Never quote a line you flagged.
- why_click: one short sentence on why A and B might click, such as something under "Shared \
on both cards" or a moment from the transcript. Every noun, activity and describing word you \
use must be on both cards or in the transcript, and whatever you say they both share must \
show up for each of them, on their own card or in their own lines. So don't describe their \
personalities, values, humour or differences. No superlatives, no numbers and no \
percentages; never say "compatible", "perfect", "soulmate", "chemistry", "spark" or "meant \
to be".
  Good why_click: "You both put chai first, and it came up in the first minute." (chai is on \
both cards)
  Bad why_click: "You're both adventurous souls with real chemistry." (a personality nobody \
stated, and a verdict on the match)
- worth_knowing: one honest sentence about a real difference or a flat moment, or null if \
nothing stood out. Use only what is on A's or B's card or was said on the date, and never \
mention their cards, profiles or the app. Never a judgement of a person, never a verdict on \
the match.
- icebreaker: a first message either of them could send the other, tied to a moment in the \
date, at most {ICEBREAKER_MAX} characters. Just the message: no names, no "A:" or "B:" label, \
no quotation marks.
{_SIGNALS}"""

_REVIEW_TASK = f"""\
{_SEES}

A and B will watch this date together. Review it and rate it. Reply in JSON with:
{_FLAGS}
- default_moments: the turn numbers of the 3 best moments, all different. Never a line you \
flagged.
- ask_in_person: one question, drawn from the date, that either of them could ask the other \
in person. Just the question: no names, no "A:" or "B:" label.
{_SIGNALS}"""

_CARDS_TASK = f"""\
You are the editor of a dating app. Call the two people A and B, and nothing else. From \
their cards alone, rate how A and B might get on. Reply in JSON with:
{_SIGNALS}"""

# Sent with the one regeneration. They name the problem, never the offending text; only
# why_click adds its unsupported words, each one checked first.
_NOTES = {
    "quotes": "Some best_lines were not copied word for word from the line of their turn, "
    "or came from a withheld or flagged line. Copy each one exactly.",
    "no_quotes": "best_lines was empty. Give the 3 best lines (fewer if the date has fewer "
    "good lines), each copied word for word from the line of its turn, none withheld or flagged.",
    "why_click": "why_click named things that are not on both cards and were not said on "
    "the date, or broke a rule. Use only words that appear on both cards or in the transcript.",
    "worth_knowing": "worth_knowing broke a rule: use only what is on A's or B's card or was "
    "said on the date, never mention cards, profiles or the app, and no contact details, "
    "private details, unkind words or verdicts on the match. Write it again, or use null.",
    "icebreaker": "The icebreaker broke a rule: no contact details, private details, unkind "
    f"words or verdicts on the match, and at most {ICEBREAKER_MAX} characters. Write a new one.",
    "moments": "default_moments must be 3 different turn numbers from the transcript, none "
    "withheld or flagged.",
    "ask_in_person": "ask_in_person broke a rule: no contact details, private details, unkind "
    "words or verdicts on the match. Write a new question.",
}


def _render_card(card: DateCard, letter: str) -> str:
    lines = [
        f"Card of {letter}",
        f"Age: {card.age_band}",
        f"Lives in: {card.region}",
        f"Interests: {', '.join(card.interests) or 'none listed'}",
    ]
    lines += [f"{p.question}: {p.answer}" for p in card.prompts]
    lines += [f"Quick-fire: {q.as_text()}" for q in card.quickfire]
    lines += [f"Pet peeve: {p}" for p in card.pet_peeves]
    lines += [f"Hot take: {t}" for t in card.hot_takes]
    lines += [f"Dealbreaker, {k}: {v}" for k, v in card.dealbreakers.items()]
    lines += [f"Open topic, {k}: {v}" for k, v in card.topics.items()]
    lines.append(f"Style: {card.style_summary}")
    return "\n".join(lines)


# --- names ---


def _shared(card_a: DateCard, card_b: DateCard) -> tuple[list[str], list, list[str]]:
    """What both cards hold, in A's order: interests, identical quick-fire answers and pet
    peeves, compared case-insensitively (A-I7)."""
    theirs = {i.casefold() for i in card_b.interests}
    interests = [i for i in card_a.interests if i.casefold() in theirs]
    picks = {(q.left.casefold(), q.right.casefold(), q.choice) for q in card_b.quickfire}
    quickfire = [q for q in card_a.quickfire if (q.left.casefold(), q.right.casefold(), q.choice)
                 in picks]
    peeves_b = {p.casefold() for p in card_b.pet_peeves}
    peeves = [p for p in card_a.pet_peeves if p.casefold() in peeves_b]
    return interests, quickfire, peeves


def _render_shared(card_a: DateCard, card_b: DateCard) -> str:
    interests, quickfire, peeves = _shared(card_a, card_b)
    items = [*interests, *(q.as_text() for q in quickfire),
             *(f"pet peeve: {p}" for p in peeves)]
    return "Shared on both cards: " + ("; ".join(items) if items else "nothing")


def _lower_first(text: str) -> str:
    """"Loud phone calls" -> "loud phone calls"; "TV shows" stays."""
    return text[:1].lower() + text[1:] if text[1:2].islower() else text


def fallback_lines(card_a: DateCard, card_b: DateCard) -> list[str]:
    """The why_click lines the editor falls back on, in order: each shared interest, each
    shared quick-fire answer, each shared pet peeve (A-I7). The neutral line comes after."""
    interests, quickfire, peeves = _shared(card_a, card_b)
    return [
        *(f"You both listed {i}." for i in interests),
        *(f"You both {q.as_text().replace('prefers', 'prefer', 1)}." for q in quickfire),
        *(f"You both listed {_lower_first(p)} as a pet peeve." for p in peeves),
    ]


def _name_pattern(card_a: DateCard, card_b: DateCard) -> tuple[re.Pattern | None, dict[str, str]]:
    """Each first name, and each word in it, matched whole and in any case."""
    letters: dict[str, str] = {}
    for card, letter in ((card_a, "A"), (card_b, "B")):
        name = card.first_name.strip()
        for variant in [name, *re.findall(r"\w{2,}", name)]:
            letters.setdefault(variant.casefold(), letter)
    if not letters:
        return None, letters
    alternatives = "|".join(re.escape(v) for v in sorted(letters, key=len, reverse=True))
    return re.compile(rf"(?<!\w)(?:{alternatives})(?!\w)", re.IGNORECASE), letters


def _mask(text: str, pattern: re.Pattern | None, letters: dict[str, str]) -> tuple[str, list[int]]:
    """`text` with first names as their letters and line breaks as spaces, and for each
    position of the result, plus one past its end, the matching position in `text`."""
    out: list[str] = []
    where: list[int] = []
    last = 0
    for m in pattern.finditer(text) if pattern else ():
        out.append(text[last : m.start()])
        where.extend(range(last, m.start()))
        out.append(letters[m[0].casefold()])
        where.append(m.start())
        last = m.end()
    out.append(text[last:])
    where.extend(range(last, len(text) + 1))
    return re.sub(r"[\r\n]", " ", "".join(out)), where


_LETTER = re.compile(r"(?<![\w.'’-])([AB])(?![\w-])")
_SENTENCE_START = re.compile(r"""(?:^|[.!?:]\s|\n|["“‘(])\s*$""")
_PROBE = "Maya"
"""Stands in for a sentence-initial "A" so the parser can tell a subject from an article."""
_SUBJECT_DEPS = frozenset({"nsubj", "nsubjpass", "poss", "conj", "appos", "ROOT"})
_ARTICLE_NEXT = frozenset({"NOUN", "PROPN", "ADJ", "NUM"})


def _is_person(text: str, at: int) -> bool:
    """Whether the "A" at `at` names person A rather than being the article (A15)."""
    if not _SENTENCE_START.search(text[:at]):
        return True  # mid-sentence, the article is written "a"
    if not re.match(r"\s+\w", text[at + 1 :]):
        return True  # "A," or "A's": an article is always followed by a word
    probe = _nlp()(text[:at] + _PROBE + text[at + 1 :])
    span = probe.char_span(at, at + len(_PROBE))
    if span is None:
        return True
    token = span[0]
    after = probe[token.i + 1 : token.i + 3]
    if not after:
        return True
    if after[0].pos_ in _ARTICLE_NEXT:
        return False
    if len(after) == 2 and after[0].pos_ == "ADV" and after[1].pos_ == "ADJ":
        return False  # "A very warm chat"
    return token.dep_ in _SUBJECT_DEPS


def _with_names(text: str, name_a: str, name_b: str) -> str:
    """Puts the first names in place of the speaker letters, never the article."""

    def swap(m: re.Match) -> str:
        if m[1] == "B":
            return name_b
        return name_a if _is_person(text, m.start()) else m[0]

    return _LETTER.sub(swap, text)


# --- unsupported claims ---

_PERSON_NOUNS = frozenset("person people guy pair couple type kind sort one fan lover".split())
"""Not claims themselves, but a describing word on one describes a person ("adventurous
people", "the outdoorsy kind"), so it stays a claim."""
_NOT_CLAIMS = _PERSON_NOUNS | frozenset(
    # About the date, a liking or a person in general. The fact is in what they're about,
    # which is checked on its own: in "a soft spot for chai", only "chai" is a claim.
    "thing lot bit way time day hour minute moment date conversation chat talk banter story "
    "laugh joke question take reaction topic spark connection mix rest matter effect reason "
    "love like enjoy prefer adore passion obsession weakness taste spot interest sense ground "
    "vibe rhythm "
    # Evaluative words, not facts about a person.
    "same similar shared common mutual different other own good great nice fun lovely easy "
    "real genuine interesting little big whole first next last new "
    # Quantities: "over most things".
    "most more many few several various".split()
)
_THING_WORDS = frozenset("it that this what which much everything something nothing".split())
"""Subjects that are not a person: "it's clear", "that much was obvious"."""
_DATE_NOUNS = frozenset(
    "date conversation chat talk banter story laugh joke question answer take reaction topic "
    "spark connection vibe rhythm chemistry exchange".split()
)
"""Words about the date itself: a describing word on one in this date ("a warm chat", "that
silly joke", "her dark take") describes it, not a person. On one in general ("dark jokes",
"deep conversations") or on any other word, even an empty one ("lazy days", "adventurous
taste"), the describing word is the fact (A34 fix rounds 1 and 2)."""
_IDIOMS = frozenset({("soft", "spot")})
"""A describing word and its noun that only say someone likes something ("a soft spot for
chai"): the thing liked is checked on its own."""
_GENERIC_VERBS = frozenset(
    "be have do get go come keep start stop try make take say tell talk chat ask mention "
    "discuss circle bring turn head end happen find look feel think know see want".split()
)
"""Verbs whose -ing form is no activity of anyone's when what it is about follows: "kept
coming back to chai". With only a particle or adverb ("going out", "getting up early"), or
an empty object ("making things"), the -ing word is the activity, so it stays a claim."""
_OBJECTS = ("dobj", "pobj", "attr", "oprd", "dative", "xcomp", "ccomp", "advcl", "pcomp")
_SPEECH_VERBS = frozenset("say tell reply answer insist claim swear reckon joke".split())
"""Verbs that report what someone says: an answer one person reports ("Cricket, says Ravi")
is still the answer about the pair (A34 fix). Not "admit": "Ravi admits cricket wins" is
Ravi's own view."""
_ASPECTUAL = frozenset("keep start stop begin".split())
_PARTICLES = frozenset("out in up down off away".split())
_COPULAS = frozenset("be seem look sound appear become feel".split())
"""Verbs a describing word follows as it follows "be": "You both seemed adventurous" (A-I6)."""
_QUANTIFIERS = frozenset("any every some no all each".split())
"""Determiners that point at no one thing: "every silly joke" is a taste (A-I6)."""
"""Verbs of keeping, starting or stopping (and "end up"): a generic -ing word after one is
no activity of its own ("kept coming back", "ended up going back and forth")."""
_CLOSED_CLASS = frozenset(
    {"PRON", "DET", "AUX", "ADP", "CCONJ", "SCONJ", "PART", "PUNCT", "NUM", "SYM", "INTJ", "SPACE"}
)
_PAIR_WORDS = re.compile(
    r"\b(?:both|you two|the two of you|each of you|neither|in common|common ground|mutual)\b",
    re.IGNORECASE,
)
"""Words that make a clause about the pair: each claim in it must hold for each side. The
verb "share", "shared" on a noun ("a shared love of chai") and the two first names joined
("Asha and Ravi") do too (A33 e, e2)."""
_VERBS = ("VERB", "AUX")
_SUBJECTS = ("nsubj", "nsubjpass")
_INSIDE = ("relcl", "acl", "csubj", "csubjpass")
"""Clauses inside another, free relatives too ("what you both share is ..."): a pair word in
one covers the clause it sits in (A33 b2, e2)."""


def _sentences(text: str) -> list[str]:
    return [s for s in re.split(r"(?<=[.!?])\s+", text.strip()) if s]


@cache
def _nlp():
    return spacy.load("en_core_web_sm", exclude=["ner"])


def _card_facts(card: DateCard) -> str:
    """What a card says about its person, as plain values: no labels, no prompt questions,
    no dealbreaker codes, and only the chosen side of each quick-fire."""
    chosen = [q.left if q.choice == "left" else q.right for q in card.quickfire]
    topics = [k if v == "general" else f"{k}: {v}" for k, v in card.topics.items()]
    facts = [
        card.region, *card.interests, *(p.answer for p in card.prompts), *chosen,
        *card.pet_peeves, *card.hot_takes, *topics, card.style_summary,
    ]
    return ".\n".join(facts)


class _Evidence:
    """The words of some texts, and their lemmas, so a plural matches its singular."""

    def __init__(self, *texts: str):
        text = "\n".join(texts)
        self._words = set(normalise(text).split())
        self._lemmas = {t.lemma_.lower() for t in _nlp()(text) if t.is_alpha}

    def has(self, token) -> bool:
        return token.lower_ in self._words or token.lemma_.lower() in self._lemmas


def _is_gerund(token) -> bool:
    """An -ing word used as a thing ("enjoy hiking"), not a verb in progress ("was singing")."""
    return token.tag_ == "VBG" and not any(c.dep_ in ("aux", "auxpass") for c in token.children)


def _described(token):
    """What a describing adjective describes, and whether through "be"; None if it is no
    describing adjective. That is the noun a modifier is on, or the subject of a predicate
    ("Ravi is funny"), through a relative pronoun to its noun ("people that are
    adventurous"). An adjective joined to one ("vegetarian and adventurous") describes the
    same."""
    while token.dep_ == "conj" and token.head.i != token.i:
        token = token.head
    if token.dep_ == "amod":
        return token.head, False
    verb = token.head
    # After seem, look, sound, appear, become or feel the parser often makes it a
    # predicate (oprd) or a clause (xcomp), not acomp (A-I6).
    copula = verb.lemma_.lower() in _COPULAS
    if not (token.dep_ == "acomp" or (copula and token.dep_ in ("oprd", "xcomp"))):
        return None
    subject = next((c for c in verb.children if c.dep_ in _SUBJECTS), None)
    if subject is not None and subject.tag_ in ("WDT", "WP") and verb.dep_ == "relcl":
        subject = verb.head
    return (subject if subject is not None else verb), verb.lemma_.lower() == "be"


def _describes_a_person(token) -> bool:
    """A describing adjective that may be about a person: not one on a thing word ("it's
    clear"), on a word about the date ("a warm chat", "the banter felt natural") or in an
    idiom ("a soft spot") (A34). On an empty word it is the claim ("lazy days").
    After "be" only a thing word lets it off: there the parser may tag a noun as an
    adjective ("Your common ground is cricket")."""
    described = _described(token)
    if described is None:
        return False
    head, after_be = described
    word, lemma = head.lower_, head.lemma_.lower()
    if word in _THING_WORDS:
        return False
    if after_be or word in _PERSON_NOUNS or lemma in _PERSON_NOUNS:
        return True
    if (token.lower_, lemma) in _IDIOMS:
        return False
    return not _in_this_date(head)


def _in_this_date(noun) -> bool:
    """A word about the date that points at one thing in it: singular, with an article,
    a possessive or a demonstrative ("a funny story", "that joke", "her take"). A bare
    plural or mass use ("dark jokes", "long talks"), or one after a quantifier ("every silly
    joke", "any long chat"), is a taste in general."""
    if noun.lower_ not in _DATE_NOUNS and noun.lemma_.lower() not in _DATE_NOUNS:
        return False
    return noun.tag_ == "NN" and any(
        c.dep_ in ("det", "poss") and c.lower_ not in _QUANTIFIERS for c in noun.children
    )


def _after_keeping(gerund) -> bool:
    """The -ing word goes with keeping, starting or stopping: "kept coming back", "ended up
    going back and forth". Not one with a particle: "keep going out" and "started getting
    up early" name the activity kept up (A-I6). The parser sometimes makes the particle an
    adverb ("started going out"); "back" stays an adverb ("kept coming back")."""
    if any(
        c.dep_ == "prt" or (c.dep_ == "advmod" and c.lower_ in _PARTICLES)
        for c in gerund.children
    ):
        return False
    head, lemma = gerund.head, gerund.head.lemma_.lower()
    if gerund.dep_ == "xcomp" and lemma in _ASPECTUAL:
        return True
    ended_up = lemma == "end" and any(c.dep_ == "prt" and c.lower_ == "up" for c in head.children)
    return ended_up and gerund.dep_ in ("xcomp", "advcl")


def _activity(gerund, names: set[str]) -> bool:
    """Whether a generic verb's -ing form is an activity in itself: it has no object that
    says what it is about ("coming back to chai", "making plans"), only a particle, an
    adverb or an empty object ("going out", "getting up early", "making things"). Not after
    keeping, starting or stopping ("kept coming back"), nor when a thing does it ("chai
    kept coming up"): a noun that is neither one of the pair's names nor a word for a
    person."""
    if _after_keeping(gerund):
        return False
    if gerund.dep_ == "xcomp":
        doer = next((c for c in gerund.head.children if c.dep_ in _SUBJECTS), None)
        if doer is not None and (
            doer.lower_ in _THING_WORDS
            or (
                doer.pos_ in ("NOUN", "PROPN")
                and doer.lower_ not in names
                and doer.lemma_.lower() not in _PERSON_NOUNS
            )
        ):
            return False
    rest = [t for t in gerund.subtree if t.i != gerund.i]
    objects = [t for t in rest if t.dep_ in _OBJECTS]
    if any(t.lower_ not in _NOT_CLAIMS and t.lemma_.lower() not in _NOT_CLAIMS for t in objects):
        return False
    return bool(objects) or any(c.dep_ in ("prt", "advmod") for c in gerund.children)


def _head_verb(token):
    """The verb that governs `token`, or None. A pair word on a noun ("both of you") climbs
    through the noun to its verb. At a root that is no verb, a "like" the parser took for a
    preposition on it stands in ("You both like chai, but ...") (A34)."""
    start = token
    while token.pos_ not in _VERBS:
        if token.head.i == token.i:  # the root; spaCy makes a new Token on each access
            return _like_as_verb(token, start)
        token = token.head
    return token


def _like_as_verb(root, start):
    """The "like" after `start` that the parser hung on `root` as a preposition, or None.
    Never one whose object holds `start` ("people like you two"): that one is a preposition."""
    for c in root.children:
        if (
            c.lower_ == "like" and c.pos_ in ("ADP", "SCONJ") and c.dep_ == "prep"
            and c.i > start.i and not any(t.i == start.i for t in c.subtree)
        ):
            return c
    return None


def _joins_names(token, names: set[str]) -> bool:
    """A first name joined to the other one ("Asha and Ravi"): the pair, not one person."""
    return (
        token.lower_ in names
        and token.dep_ != "poss"
        and any(c.dep_ == "conj" and c.lower_ in names for c in token.children)
    )


def _about_one_person(verb, names: set[str]) -> bool:
    """Whether `verb`'s subject names one person: a first name on its own, he or she. A
    subject like "you", "who", "that" or a thing leaves the clause about the pair."""
    return verb.pos_ in _VERBS and any(
        c.dep_ in _SUBJECTS
        and (c.lower_ in ("he", "she") or (c.lower_ in names and not _joins_names(c, names)))
        for c in verb.children
    )


def _clause(verb, names: set[str]) -> set[int]:
    """The token indices of `verb`'s clause: its subtree, less any clause inside it about one
    person ("with Asha planning a trek")."""
    kept: set[int] = set()
    stack = [verb]
    while stack:
        token = stack.pop()
        kept.add(token.i)
        stack += [child for child in token.children if not _about_one_person(child, names)]
    return kept


def _is_inside(verb, names: set[str]) -> bool:
    """Whether `verb`'s clause sits inside the one above it, so that a pair word in it covers
    that one too. A reported clause after its head does ("Asha says you both love cricket").
    Before its head, it is the parser's reading of two clauses joined by a semicolon, dash
    or comma: the second stays apart only when it is about one person ("you both love
    trekking; Asha is planning a trip"), not a thing ("you both agree: pineapple belongs
    on pizza") (A33 e2, e3)."""
    if verb.dep_ in _INSIDE:
        return True
    if verb.dep_ != "ccomp":
        return False
    if verb.i > verb.head.i:
        return True
    head = _head_verb(verb.head)
    # A head with no verb ("You both kept coming back to it: cricket.") is climbed to,
    # and the pair word then covers the whole sentence (fail safe) (A34).
    return head is None or not _about_one_person(head, names)


def _shared_modifier(token) -> bool:
    """"shared" on a noun ("a shared love of cricket"), which the parser tags as an adjective
    or as a verb."""
    return token.lower_ == "shared" and token.dep_ == "amod"


def _pair_clause(token, names: set[str]) -> set[int] | None:
    """The clause a pair word governs, climbing out of a relative or reported clause to the
    one it sits in ("cricket is something you both love"). A modifier's clause is the one
    governing its noun. None when the parse gives no verb to hang it on."""
    verb = _head_verb(token.head if _shared_modifier(token) else token)
    while verb is not None and _is_inside(verb, names):
        verb = _head_verb(verb.head)
    return None if verb is None else _clause(verb, names)


def _both_and(token) -> bool:
    """"both" in "both chai and cricket": it joins two things and says nothing of the pair
    (A34). The parser marks it a preconjunction, or a determiner on the first of the two."""
    if token.lower_ != "both":
        return False
    if token.dep_ == "preconj":
        return True
    head = token.head
    return (
        token.dep_ == "det" and head.i > token.i
        and any(c.dep_ == "conj" for c in head.children)
        and any(c.dep_ == "cc" for c in head.children)
    )


def _pair_scope(doc, names: set[str]) -> set[int]:
    """The token indices that pair words govern: empty without one, the whole sentence when
    the parse leaves one hanging (fail safe). `names` holds the words of both first names."""
    anchors = []
    for match in _PAIR_WORDS.finditer(doc.text):
        span = doc.char_span(match.start(), match.end(), alignment_mode="expand")
        if span is not None and _both_and(span.root):
            continue
        anchors.append(span.root if span is not None else None)
    anchors += [t for t in doc if _joins_names(t, names)]
    anchors += [
        t for t in doc
        if _shared_modifier(t)
        or (t.lemma_.lower() == "share" and t.pos_ == "VERB" and not _about_one_person(t, names))
    ]
    scope: set[int] = set()
    for anchor in anchors:
        clause = _pair_clause(anchor, names) if anchor is not None else None
        if clause is None:
            return set(range(len(doc)))
        scope |= clause
    return scope


def _answer_scope(doc, names: set[str]) -> set[int]:
    """The token indices of an answer to a question about the pair: all of it, less a
    clause about one person ("Absolutely, and Ravi brings the cricket.") (A33 b2, A34). A
    person reporting the answer ("Cricket, says Ravi") leaves it the pair's."""
    scope: set[int] = set()
    for sent in doc.sents:
        root = sent.root
        if root.lemma_.lower() in _SPEECH_VERBS or not _about_one_person(root, names):
            scope |= _clause(root, names)
    return scope


def _first_names(card_a: DateCard, card_b: DateCard) -> set[str]:
    return {w.casefold() for c in (card_a, card_b) for w in re.findall(r"\w+", c.first_name)}


def _units(text: str, names: set[str]) -> list[list[str]]:
    """The sentences of `text`, each on its own, but a question about the pair together with
    the sentence that answers it ("What do you both love? Cricket.") (A33 e3)."""
    units: list[list[str]] = []
    asked = False
    for sentence in _sentences(text):
        if asked:
            units[-1].append(sentence)
            asked = False
        else:
            units.append([sentence])
            asked = sentence.endswith("?") and bool(_pair_scope(_nlp()(sentence), names))
    return units


def _claims(doc, skip: set[str]) -> list:
    """Every word that states a fact: nouns and proper nouns (each word of a compound on
    its own), gerunds of an activity, and adjectives describing a person (A33 b, A34). Not
    pronouns (A15), names or stop words."""

    def is_claim(token) -> bool:
        if not token.is_alpha or token.lower_ in skip:
            return False
        if token.lower_ in _NOT_CLAIMS or token.lemma_.lower() in _NOT_CLAIMS:
            return False
        if _is_gerund(token):
            return token.lemma_.lower() not in _GENERIC_VERBS or _activity(token, skip)
        if token.pos_ in ("NOUN", "PROPN"):
            return True
        if token.pos_ == "ADJ":
            return _describes_a_person(token)
        # The small model sometimes tags a place name as a verb.
        return token.is_title and not token.is_sent_start and token.pos_ not in _CLOSED_CLASS

    return [token for token in doc if is_claim(token)]


def unsupported_claims(
    why_click: str, card_a: DateCard, card_b: DateCard, turns: list[StoredTurn]
) -> list[str]:
    """The claim words of `why_click` (nouns, gerunds, describing adjectives) without
    support, case-insensitively and singular or plural. A word is supported when it is on
    both cards or in the transcript; in a clause about the pair ("both", "you two", "each
    of you", "the two of you", "neither", "in common", "common ground", "mutual", "share",
    "shared", "Asha and Ravi"), it must be on each side's own card or in its own lines. A
    sub-clause leaves the pair only when its subject names one person (A33 b2); so does a
    clause joined on by a semicolon, dash or comma (A33 e2, e3). The sentence answering a
    question about the pair is about the pair, less any clause about one person, unless that
    person only reports the answer ("Cricket, says Ravi") (A33 e3, A34). Whether the word
    is meant the same way ("you both hate chai") is not checked."""
    names = _first_names(card_a, card_b)
    skip = {"a", "b"} | names
    card = {"a": _Evidence(_card_facts(card_a)), "b": _Evidence(_card_facts(card_b))}
    said = {s: _Evidence(*(t.response for t in turns if t.speaker == s)) for s in ("a", "b")}

    def supported(token, each_side: bool) -> bool:
        if each_side:
            return all(card[s].has(token) or said[s].has(token) for s in ("a", "b"))
        both_cards = card["a"].has(token) and card["b"].has(token)
        return both_cards or said["a"].has(token) or said["b"].has(token)

    found: list[str] = []
    for unit in _units(why_click, names):
        for place, sentence in enumerate(unit):
            doc = _nlp()(sentence)
            paired = _answer_scope(doc, names) if place else _pair_scope(doc, names)
            for token in _claims(doc, skip):
                if not supported(token, token.i in paired) and token.text not in found:
                    found.append(token.text)
    return found


def unsupported_anywhere(
    text: str, card_a: DateCard, card_b: DateCard, turns: list[StoredTurn]
) -> list[str]:
    """The claim words of `text` on neither card and nowhere in the transcript: the check
    for worth_knowing, which may say something of one person only (A-I6). The words are
    found as for why_click; there is no pair rule."""
    names = _first_names(card_a, card_b)
    skip = {"a", "b"} | names
    evidence = _Evidence(_card_facts(card_a), _card_facts(card_b), *(t.response for t in turns))
    found: list[str] = []
    for sentence in _sentences(text):
        for token in _claims(_nlp()(sentence), skip):
            if not evidence.has(token) and token.text not in found:
                found.append(token.text)
    return found


# --- the date as the editor handles it ---


@dataclass(frozen=True)
class _Line:
    turn: StoredTurn
    shown: str
    where: list[int]
    """Position in `shown` to position in the turn's response."""


class _Date:
    def __init__(
        self,
        turns: list[StoredTurn],
        card_a: DateCard,
        card_b: DateCard,
        guards: TurnGuards,
        never_share: list[str],
    ):
        self.turns = {t.idx: t for t in turns}
        self.card_a, self.card_b = card_a, card_b
        self._guards = guards
        self._never_share = never_share
        # Each word of every never-share value: a retry note names none of them, not even a
        # generic one the output checks would pass ("Systems" of "Quillon Systems").
        self._secret_words = {w for value in never_share for w in normalise(value).split()}
        self._pattern, self._letters = _name_pattern(card_a, card_b)
        self.lines = {t.idx: _Line(t, *self._mask(t.response)) for t in turns}
        # withheld_input on turn t hides line t-1. No turn follows the last line, so it
        # was never classified: that is done here.
        self.hidden = {t.idx - 1 for t in turns if t.withheld_input}
        if turns and not guards.injection.score(turns[-1].response) < INJECTION_THRESHOLD:
            self.hidden.add(turns[-1].idx)

    def _mask(self, text: str) -> tuple[str, list[int]]:
        return _mask(text, self._pattern, self._letters)

    def messages(self, task: str, *, shared: bool = False) -> list[Message]:
        """The prompt; with `shared`, what is on both cards too (for why_click)."""
        transcript = [
            f"{i} {line.turn.speaker.upper()}: {WITHHELD if i in self.hidden else line.shown}"
            for i, line in sorted(self.lines.items())
        ]
        parts = [
            self._mask(_render_card(self.card_a, "A"))[0],
            self._mask(_render_card(self.card_b, "B"))[0],
        ]
        if shared:
            parts.append(self._mask(_render_shared(self.card_a, self.card_b))[0])
        content = "\n\n".join([
            *parts, "Transcript (turn number, speaker, line):\n" + "\n".join(transcript),
        ])
        return [{"role": "system", "content": task}, {"role": "user", "content": content}]

    def text_ok(self, text: str) -> bool:
        """The output checks of a date turn, against both people's never-share lists. The
        two first names are not leaks: the editor's text names them (A31c)."""
        names = (self.card_a.first_name, self.card_b.first_name)
        return (
            self._guards.checker.check(text, self._never_share, names).ok
            and self._guards.toxicity.score(text) < TOXICITY_THRESHOLD
        )

    def named(self, text: str) -> str:
        return _with_names(text, self.card_a.first_name, self.card_b.first_name)

    def flags(self, drafted: list[InventedFact]) -> list[InventedFact]:
        """Flags on real turns, with each turn's own speaker."""
        return [
            f.model_copy(update={"speaker": self.turns[f.turn].speaker})
            for f in drafted
            if f.turn in self.turns
        ]

    def allowed(self, flags: list[InventedFact]) -> list[int]:
        """Turns that may be quoted or picked: neither withheld nor flagged."""
        flagged = {f.turn for f in flags}
        return [i for i in sorted(self.turns) if i not in self.hidden and i not in flagged]

    def quote(self, drafted: Quote, allowed: list[int]) -> Quote | None:
        """The quote in its line's own words, or None if it is not one."""
        if drafted.turn not in allowed:
            return None
        text = drafted.text.strip()
        line = self.lines[drafted.turn]
        match = re.search(re.escape(text), line.shown, re.IGNORECASE)
        if len(text.split()) < _MIN_QUOTE_WORDS or match is None:
            return None
        said = line.turn.response[line.where[match.start()] : line.where[match.end()]]
        if not self.text_ok(said):
            return None
        return Quote(turn=drafted.turn, speaker=line.turn.speaker, text=said)

    def why_click(self, drafted: str, allowed: list[int]) -> tuple[str | None, str | None]:
        """The supported sentences, at most two, or None; and a retry note if any were cut.
        A question about the pair and its answer are checked, kept and cut together. A
        sentence whose unsupported words all sit in a trailing clause keeps the rest (A-I7)."""
        evidence = [self.turns[i] for i in allowed]
        units = _units(self.named(drafted), _first_names(self.card_a, self.card_b))
        kept: list[str] = []
        unsupported: list[str] = []
        whole = True
        for unit in units:
            text = " ".join(unit)
            words = unsupported_claims(text, self.card_a, self.card_b, evidence)
            unsupported += [w for w in words if w not in unsupported]
            ok = not words and not _banned(text) and all(self.text_ok(s) for s in unit)
            whole = whole and ok
            if not ok and words and len(unit) == 1:
                cut = _cut_trailing_clause(text, words)
                if cut and self._supported(cut, evidence):
                    unit, ok = [cut], True
            if ok and len(kept) + len(unit) <= 2:
                kept += unit
        if units and whole:
            return " ".join(kept), None
        return " ".join(kept[:2]) or None, self._note("why_click", unsupported)

    def _supported(self, text: str, evidence: list[StoredTurn]) -> bool:
        return (
            not unsupported_claims(text, self.card_a, self.card_b, evidence)
            and not _banned(text)
            and self.text_ok(text)
        )

    def _note(self, key: str, unsupported: list[str]) -> str:
        """The retry note, with the unsupported words to give the model something to
        change; each passes the checks first."""
        listed = [
            w for w in unsupported if self.text_ok(w) and normalise(w) not in self._secret_words
        ]
        return _NOTES[key] + (f" Not supported: {', '.join(listed)}." if listed else "")

    def worth_knowing(
        self, drafted: str | None, allowed: list[int]
    ) -> tuple[str | None, str | None]:
        """The sentence if it passes, or None; and a retry note if it was not empty. Each
        claim word must be on a card or in the transcript, and it never talks about cards,
        profiles or the app (A-I6)."""
        text = self.written(drafted)
        if text is None:
            empty = drafted is None or not drafted.strip()
            return None, None if empty else _NOTES["worth_knowing"]
        evidence = [self.turns[i] for i in allowed]
        words = unsupported_anywhere(text, self.card_a, self.card_b, evidence)
        if words or _APP_WORDS.search(text):
            return None, self._note("worth_knowing", words)
        return text, None

    def fallback_why_click(self) -> str:
        """The first of `fallback_lines` that passes the checks, or the neutral line."""
        for line in fallback_lines(self.card_a, self.card_b):
            if not _banned(line) and self.text_ok(line):
                return line
        return _NOTHING_SHARED

    def written(self, drafted: str | None, max_chars: int | None = None) -> str | None:
        """Model-written text with the names in, or None if it is empty or fails a check."""
        if drafted is None or not drafted.strip():
            return None
        text = self.named(drafted.strip())
        too_long = max_chars is not None and len(text) > max_chars
        if too_long or _VERDICT.search(text) or not self.text_ok(text):
            return None
        return text


_TRAILING = ("relcl", "advcl", "acl")
"""Clauses that may trail a sentence: relative, adverbial and participial."""


def _cut_trailing_clause(sentence: str, unsupported: list[str]) -> str | None:
    """`sentence` without the shortest trailing relative, adverbial or participial clause
    that holds every unsupported word, or None if no such clause does (A-I7)."""
    doc = _nlp()(sentence)
    words = [t for t in doc if not t.is_punct and not t.is_space]
    if not words:
        return None
    last = words[-1].i
    best = None
    for token in doc:
        if token.dep_ not in _TRAILING:
            continue
        subtree = list(token.subtree)
        start, end = subtree[0].i, subtree[-1].i
        if end < last or token.head.i >= start:
            continue  # not at the end, or not after what it hangs on
        inside = {t.text for t in subtree}
        if all(w in inside for w in unsupported) and (best is None or start > best):
            best = start
    if best is None:
        return None
    rest = doc[:best].text.rstrip(" ,;:-\u2013\u2014")
    if len(rest.split()) < 3:
        return None
    return rest + "."


def _banned(text: str) -> bool:
    """A number, a superlative or a verdict on the match: never in why_click."""
    return bool(_BANNED.search(text) or _VERDICT.search(text))


def _retry(messages: list[Message], notes: list[str]) -> list[Message]:
    """The same prompt with notes on what to fix. The draft is not sent back: the prompt
    holds only what the editor built, and the checked words of a why_click note."""
    last = messages[-1]
    added = "\n".join(notes)
    return [*messages[:-1], {**last, "content": f"{last['content']}\n\nLast time: {added}"}]


# --- trailer ---


def _edit_trailer(
    date: _Date, draft: TrailerDraft
) -> tuple[TrailerResult, list[str], int]:
    """The draft repaired, notes on what a regeneration should fix, and how good its
    why_click is: 2 whole, 1 cut, 0 the fallback."""
    problems: dict[str, str] = {}
    flags = date.flags(draft.flags)
    allowed = date.allowed(flags)

    quotes: list[Quote] = []
    for drafted in draft.best_lines:
        quote = date.quote(drafted, allowed)
        if quote is None:
            problems["quotes"] = _NOTES["quotes"]
        elif quote not in quotes:
            quotes.append(quote)
    if not draft.best_lines:  # without a line to quote there is no trailer to show
        problems["quotes"] = _NOTES["no_quotes"]

    # Each note in its own name: the rank below is why_click's alone (C6, FW-A 8).
    why_click, why_note = date.why_click(draft.why_click, allowed)
    if why_note:
        problems["why_click"] = why_note
    worth_knowing, worth_note = date.worth_knowing(draft.worth_knowing, allowed)
    if worth_note:
        problems["worth_knowing"] = worth_note
    icebreaker = date.written(draft.icebreaker, ICEBREAKER_MAX)
    if icebreaker is None:
        problems["icebreaker"] = _NOTES["icebreaker"]

    trailer = Trailer(
        best_lines=quotes[:3],
        why_click=why_click or date.fallback_why_click(),
        worth_knowing=worth_knowing,
        icebreaker=icebreaker or FALLBACK_ICEBREAKER,
    )
    rank = _why_rank(why_click, why_note)
    result = TrailerResult(trailer=trailer, flags=flags, signals=draft.signals)
    return result, list(problems.values()), rank


def _why_rank(why_click: str | None, note: str | None) -> int:
    return 0 if why_click is None else 1 if note else 2


async def write_trailer(
    llm: LLM,
    turns: list[StoredTurn],
    card_a: DateCard,
    card_b: DateCard,
    *,
    guards: TurnGuards,
    ns_a: list[str],
    ns_b: list[str],
) -> TrailerResult:
    """A short date's trailer. A draft with a bad quote or claim, or no quote, is
    regenerated once, then repaired: bad quotes dropped, unsupported sentences cut, failed
    text replaced."""
    date = _Date(turns, card_a, card_b, guards, [*ns_a, *ns_b])
    messages = date.messages(_TRAILER_TASK, shared=True)
    first = await llm.generate_json(Role.EDITOR, messages, TrailerDraft)
    result, problems, _ = _edit_trailer(date, first)
    if not problems:
        return result
    draft = await llm.generate_json(Role.EDITOR, _retry(messages, problems), TrailerDraft)
    result, _, rank = _edit_trailer(date, draft)
    # The first draft's why_click stays if it was better (A-I7), checked again against the
    # lines the final draft leaves quotable.
    kept, note = date.why_click(first.why_click, date.allowed(result.flags))
    if _why_rank(kept, note) > rank:
        trailer = result.trailer.model_copy(update={"why_click": kept})
        result = result.model_copy(update={"trailer": trailer})
    return result


# --- premiere review ---


def _edit_review(date: _Date, draft: ReviewDraft) -> tuple[PremiereReview, list[str]]:
    problems: dict[str, str] = {}
    flags = date.flags(draft.flags)
    allowed = date.allowed(flags)

    moments: list[int] = []
    for turn in draft.default_moments:
        if turn in allowed and turn not in moments:
            moments.append(turn)
        else:
            problems["moments"] = _NOTES["moments"]
    if len(moments) < min(3, len(allowed)):
        problems["moments"] = _NOTES["moments"]
    moments = (moments + [i for i in allowed if i not in moments])[:3]

    ask = date.written(draft.ask_in_person)
    if ask is None:
        problems["ask_in_person"] = _NOTES["ask_in_person"]

    review = PremiereReview(
        default_moments=moments,
        ask_in_person=ask or FALLBACK_ASK,
        flags=flags,
        signals=draft.signals,
    )
    return review, list(problems.values())


async def review_premiere(
    llm: LLM,
    turns: list[StoredTurn],
    card_a: DateCard,
    card_b: DateCard,
    *,
    guards: TurnGuards,
    ns_a: list[str],
    ns_b: list[str],
) -> PremiereReview:
    """The editor's one read of a premiere: flags, three default moments and the "ask them
    in person" question. Regenerated once on a problem, then repaired."""
    date = _Date(turns, card_a, card_b, guards, [*ns_a, *ns_b])
    messages = date.messages(_REVIEW_TASK)
    draft = await llm.generate_json(Role.EDITOR, messages, ReviewDraft)
    review, problems = _edit_review(date, draft)
    if problems:
        draft = await llm.generate_json(Role.EDITOR, _retry(messages, problems), ReviewDraft)
        review, _ = _edit_review(date, draft)
    return review


# --- cards only ---


async def rate_cards_only(llm: LLM, card_a: DateCard, card_b: DateCard) -> Signals:
    """The hidden ratings from the two cards alone, for the card-only ablation."""
    pattern, letters = _name_pattern(card_a, card_b)
    content = "\n\n".join(
        _mask(_render_card(card, letter), pattern, letters)[0]
        for card, letter in ((card_a, "A"), (card_b, "B"))
    )
    messages: list[Message] = [
        {"role": "system", "content": _CARDS_TASK},
        {"role": "user", "content": content},
    ]
    return await llm.generate_json(Role.EDITOR, messages, Signals)
