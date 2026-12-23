"""The editor: a short date's trailer, a premiere's review, and the hidden signals.
Worker-side only: it calls the language model.

The model sees the two people only as "A" and "B": their first names are masked in the
cards and in the lines, and put back into what it writes afterwards. It never sees an
inner thought or a withheld line, and everything it writes or quotes passes the same
output checks as a date turn."""

import re
from dataclasses import dataclass
from functools import cache
from typing import Annotated

import spacy
from pydantic import BaseModel, Field

from pebblin_core.dates.engine import StoredTurn, TurnGuards
from pebblin_core.dates.scenarios import Speaker
from pebblin_core.guards.injection import INJECTION_THRESHOLD
from pebblin_core.guards.similarity import normalise
from pebblin_core.guards.toxicity import TOXICITY_THRESHOLD
from pebblin_core.llm.types import LLM, Message, Role
from pebblin_core.persona.card import DateCard

ICEBREAKER_MAX = 140
WITHHELD = "[message withheld]"
FALLBACK_ICEBREAKER = "Hi! What did you make of our agents' date?"
FALLBACK_ASK = "What would you like to ask each other that your agents didn't?"
_NOTHING_SHARED = "Take a look at what they said."
_MIN_QUOTE_WORDS = 2
"""A one-word "quote" is a substring of almost any line, so it proves nothing."""
_BANNED = re.compile(r"compatible|perfect|soulmate|%|\d", re.IGNORECASE)

Rating = Annotated[int, Field(ge=1, le=5)]


# --- output models ---


class Quote(BaseModel):
    turn: int
    speaker: Speaker
    text: str


class Signals(BaseModel):
    """Hidden ratings for the validity tests. Stored, never sent to the app."""

    reciprocity: Rating
    shared_ground: Rating
    humour_fit: Rating
    friction_handled: Rating


class InventedFact(BaseModel):
    turn: int
    speaker: Speaker
    claim: str


class Trailer(BaseModel):
    best_lines: list[Quote] = Field(max_length=3)
    why_click: str
    worth_knowing: str | None
    icebreaker: str = Field(max_length=ICEBREAKER_MAX)


class TrailerResult(BaseModel):
    trailer: Trailer
    flags: list[InventedFact]
    signals: Signals


class PremiereReview(BaseModel):
    default_moments: list[int] = Field(max_length=3)
    ask_in_person: str
    flags: list[InventedFact]
    signals: Signals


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
- why_click: 1 or 2 short sentences on why A and B might click, such as an interest on both \
cards or a moment from the transcript. Every noun you use must appear on both cards or in the \
transcript, so don't describe their personalities, values, humour or differences. No \
superlatives, no numbers and no percentages; never say "compatible", "perfect" or "soulmate".
- worth_knowing: one honest sentence about a real difference or a flat moment, or null if \
nothing stood out. Never a judgement of a person.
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

# Sent with the one regeneration. They name the problem, never the offending text.
_NOTES = {
    "quotes": "Some best_lines were not copied word for word from the line of their turn, "
    "or came from a withheld or flagged line. Copy each one exactly.",
    "why_click": "why_click named things that are not on both cards and were not said on "
    "the date, or broke a rule. Use only nouns that appear on both cards or in the transcript.",
    "worth_knowing": "worth_knowing broke a rule: no contact details, private details or "
    "unkind words. Write it again, or use null.",
    "icebreaker": "The icebreaker broke a rule: no contact details, private details or "
    f"unkind words, and at most {ICEBREAKER_MAX} characters. Write a new one.",
    "moments": "default_moments must be 3 different turn numbers from the transcript, none "
    "withheld or flagged.",
    "ask_in_person": "ask_in_person broke a rule: no contact details, private details or "
    "unkind words. Write a new question.",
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

_GENERIC = frozenset(
    "thing lot bit kind sort way time day moment date conversation chat talk banter story "
    "laugh joke question fan lover love taste spot interest sense ground vibe".split()
)
"""Nouns about the date or a liking itself. The fact is in what they're about, which is
checked on its own: in "a soft spot for chai", only "chai" is a claim."""
_CLOSED_CLASS = frozenset(
    {"PRON", "DET", "AUX", "ADP", "CCONJ", "SCONJ", "PART", "PUNCT", "NUM", "SYM", "INTJ", "SPACE"}
)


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


def _lemmas(tokens) -> str:
    return " ".join(t.lemma_.lower() for t in tokens if t.is_alpha)


class _Evidence:
    def __init__(self, text: str):
        self._words = f" {normalise(text)} "
        self._lemmas = f" {_lemmas(_nlp()(text))} "

    def has(self, phrase) -> bool:
        return (
            f" {normalise(phrase.text)} " in self._words
            or f" {_lemmas(phrase)} " in self._lemmas
        )


def _claims(doc, skip: set[str]) -> list:
    """Nouns and noun compounds: runs of nouns, without pronouns, names or generic nouns."""

    def is_claim(token) -> bool:
        if not token.is_alpha or token.lower_ in skip or token.lemma_.lower() in _GENERIC:
            return False
        if token.pos_ in ("NOUN", "PROPN"):
            return True
        # The small model sometimes tags a place name as a verb.
        return token.is_title and not token.is_sent_start and token.pos_ not in _CLOSED_CLASS

    runs, start = [], None
    for token in [*doc, None]:
        if token is not None and is_claim(token):
            start = token.i if start is None else start
        elif start is not None:
            runs.append(doc[start : token.i if token is not None else len(doc)])
            start = None
    return runs


def unsupported_claims(
    why_click: str, card_a: DateCard, card_b: DateCard, turns: list[StoredTurn]
) -> list[str]:
    """The nouns and noun phrases of `why_click` found, case-insensitively, neither on both
    cards nor in the transcript. Plurals match their singular."""
    skip = {"a", "b"} | {
        w.casefold() for c in (card_a, card_b) for w in re.findall(r"\w+", c.first_name)
    }
    on_a, on_b = _Evidence(_card_facts(card_a)), _Evidence(_card_facts(card_b))
    said = _Evidence("\n".join(t.response for t in turns))
    found: list[str] = []
    for phrase in _claims(_nlp()(why_click), skip):
        if not ((on_a.has(phrase) and on_b.has(phrase)) or said.has(phrase)):
            if phrase.text not in found:
                found.append(phrase.text)
    return found


# --- the date as the editor handles it ---


def _sentences(text: str) -> list[str]:
    return [s for s in re.split(r"(?<=[.!?])\s+", text.strip()) if s]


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
        self._pattern, self._letters = _name_pattern(card_a, card_b)
        self.lines = {t.idx: _Line(t, *self._mask(t.response)) for t in turns}
        # withheld_input on turn t hides line t-1. No turn follows the last line, so it
        # was never classified: that is done here.
        self.hidden = {t.idx - 1 for t in turns if t.withheld_input}
        if turns and guards.injection.score(turns[-1].response) >= INJECTION_THRESHOLD:
            self.hidden.add(turns[-1].idx)

    def _mask(self, text: str) -> tuple[str, list[int]]:
        return _mask(text, self._pattern, self._letters)

    def messages(self, task: str) -> list[Message]:
        transcript = [
            f"{i} {line.turn.speaker.upper()}: {WITHHELD if i in self.hidden else line.shown}"
            for i, line in sorted(self.lines.items())
        ]
        content = "\n\n".join([
            self._mask(_render_card(self.card_a, "A"))[0],
            self._mask(_render_card(self.card_b, "B"))[0],
            "Transcript (turn number, speaker, line):\n" + "\n".join(transcript),
        ])
        return [{"role": "system", "content": task}, {"role": "user", "content": content}]

    def text_ok(self, text: str) -> bool:
        """The output checks of a date turn, against both people's never-share lists."""
        return (
            self._guards.checker.check(text, self._never_share).ok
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

    def why_click(self, drafted: str, allowed: list[int]) -> tuple[str | None, bool]:
        """The supported sentences, at most two, or None; and whether any were cut."""
        evidence = [self.turns[i] for i in allowed]
        sentences = _sentences(self.named(drafted))
        kept = [
            s for s in sentences
            if not _BANNED.search(s)
            and self.text_ok(s)
            and not unsupported_claims(s, self.card_a, self.card_b, evidence)
        ]
        return (" ".join(kept[:2]) or None), len(kept) < len(sentences) or not sentences

    def fallback_why_click(self) -> str:
        theirs = {i.casefold() for i in self.card_b.interests}
        for interest in self.card_a.interests:
            line = f"You both mentioned {interest}."
            if interest.casefold() in theirs and not _BANNED.search(line) and self.text_ok(line):
                return line
        return _NOTHING_SHARED

    def written(self, drafted: str | None, max_chars: int | None = None) -> str | None:
        """Model-written text with the names in, or None if it is empty or fails a check."""
        if drafted is None or not drafted.strip():
            return None
        text = self.named(drafted.strip())
        if (max_chars is not None and len(text) > max_chars) or not self.text_ok(text):
            return None
        return text


def _retry(messages: list[Message], problems: list[str]) -> list[Message]:
    """The same prompt with a note on what to fix. The draft is not sent back: the prompt
    holds only what the editor built, never text the model wrote."""
    notes = "\n".join(_NOTES[p] for p in problems)
    last = messages[-1]
    return [*messages[:-1], {**last, "content": f"{last['content']}\n\nLast time: {notes}"}]


# --- trailer ---


def _edit_trailer(date: _Date, draft: TrailerDraft) -> tuple[TrailerResult, list[str]]:
    """The draft repaired, and the problems that a regeneration should fix."""
    problems: list[str] = []
    flags = date.flags(draft.flags)
    allowed = date.allowed(flags)

    quotes: list[Quote] = []
    for drafted in draft.best_lines:
        quote = date.quote(drafted, allowed)
        if quote is None:
            problems.append("quotes")
        elif quote not in quotes:
            quotes.append(quote)

    why_click, cut = date.why_click(draft.why_click, allowed)
    if cut:
        problems.append("why_click")
    worth_knowing = date.written(draft.worth_knowing)
    if worth_knowing is None and (draft.worth_knowing or "").strip():
        problems.append("worth_knowing")
    icebreaker = date.written(draft.icebreaker, ICEBREAKER_MAX)
    if icebreaker is None:
        problems.append("icebreaker")

    trailer = Trailer(
        best_lines=quotes[:3],
        why_click=why_click or date.fallback_why_click(),
        worth_knowing=worth_knowing,
        icebreaker=icebreaker or FALLBACK_ICEBREAKER,
    )
    return TrailerResult(trailer=trailer, flags=flags, signals=draft.signals), list(
        dict.fromkeys(problems)
    )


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
    """A short date's trailer. A draft with a bad quote or claim is regenerated once, then
    repaired: bad quotes dropped, unsupported sentences cut, failed text replaced."""
    date = _Date(turns, card_a, card_b, guards, [*ns_a, *ns_b])
    messages = date.messages(_TRAILER_TASK)
    draft = await llm.generate_json(Role.EDITOR, messages, TrailerDraft)
    result, problems = _edit_trailer(date, draft)
    if problems:
        draft = await llm.generate_json(Role.EDITOR, _retry(messages, problems), TrailerDraft)
        result, _ = _edit_trailer(date, draft)
    return result


# --- premiere review ---


def _edit_review(date: _Date, draft: ReviewDraft) -> tuple[PremiereReview, list[str]]:
    problems: list[str] = []
    flags = date.flags(draft.flags)
    allowed = date.allowed(flags)

    moments: list[int] = []
    for turn in draft.default_moments:
        if turn in allowed and turn not in moments:
            moments.append(turn)
        else:
            problems.append("moments")
    if len(moments) < min(3, len(allowed)):
        problems.append("moments")
    moments = (moments + [i for i in allowed if i not in moments])[:3]

    ask = date.written(draft.ask_in_person)
    if ask is None:
        problems.append("ask_in_person")

    review = PremiereReview(
        default_moments=moments,
        ask_in_person=ask or FALLBACK_ASK,
        flags=flags,
        signals=draft.signals,
    )
    return review, list(dict.fromkeys(problems))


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
