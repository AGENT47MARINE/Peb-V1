"""Plain helpers for the trailer tests: `from trailers_helpers import ...`."""

from random import Random

from psycopg.types.json import Jsonb

from helpers import all_
from pebblin_core.config import Settings
from pebblin_core.dates.editor import InventedFact, Quote, Signals, TrailerDraft
from pebblin_core.dates.engine import TurnGuards, TurnOutput
from pebblin_core.dates.scenarios import make_spec
from pebblin_core.guards.output import OutputChecker
from pebblin_core.guards.pii import RegexPiiDetector
from pebblin_core.llm.fake import FakeLLM
from pebblin_core.matching.modes import Consents
from pebblin_core.persona.card import DateCard
from pebblin_worker.handlers import Deps

ASHA = DateCard(
    first_name="Asha",
    age_band="25–29",
    region="Mumbai",
    interests=["chai", "trekking"],
    prompts=[
        {"question": "Perfect Sunday", "answer": "A slow breakfast, then a trek to Sinhagad."}
    ],
    quickfire=[{"left": "plan it", "right": "wing it", "choice": "left"}],
    pet_peeves=["People who are late without texting"],
    hot_takes=[],
    dealbreakers={"kids": "open", "smoking": "no"},
    topics={"work": "I design apps"},
    style_summary="Warm, a little teasing.",
    style_notes=[],
    version=1,
    hash="asha-1",
)
RAVI = DateCard(
    first_name="Ravi",
    age_band="30–34",
    region="Mumbai",
    interests=["chai", "cricket"],
    prompts=[{"question": "Green flag", "answer": "Someone who laughs at their own jokes."}],
    quickfire=[{"left": "beach", "right": "mountains", "choice": "right"}],
    pet_peeves=["Loud phone calls on trains"],
    hot_takes=["Pineapple belongs on pizza"],
    dealbreakers={"kids": "want", "smoking": "no"},
    topics={},
    style_summary="Dry humour.",
    style_notes=[],
    version=1,
    hash="ravi-1",
)
LINES = [
    "Hey, I'm Asha! I got here early and already ordered a masala chai.",
    "Ravi. Good call, chai is the only reason I leave the house before ten.",
    "Ha, same. Do you trek at all, or are you more of a sports person?",
    "Cricket, always. Mountains I like, but I'd rather watch the sunrise than climb to it.",
    "That's fair. My Sunday plan is a slow breakfast and then Sinhagad.",
    "Honestly, pineapple belongs on pizza, and I'll die on that hill.",
    "Bold. I'll allow it if you're never late without texting.",
    "Deal. I'd like to hear about Sinhagad over another chai.",
]
SIGNALS = Signals(reciprocity=4, shared_ground=3, humour_fit=4, friction_handled=2)
QUOTES = [
    Quote(turn=0, speaker="a", text="I got here early and already ordered a masala chai"),
    Quote(turn=3, speaker="b", text="I'd rather watch the sunrise than climb to it"),
    Quote(turn=5, speaker="b", text="pineapple belongs on pizza, and I'll die on that hill"),
]
ICEBREAKER = "Still thinking about that chai. Same order next time?"
FLAGGED_TURN = 6
DRAFT = TrailerDraft(
    flags=[InventedFact(turn=FLAGGED_TURN, speaker="a", claim="never late")],
    best_lines=QUOTES,
    why_click="You both like chai.",
    worth_knowing=None,
    icebreaker=ICEBREAKER,
    signals=SIGNALS,
)
CONTENT = {
    "best_lines": [q.model_dump() for q in QUOTES],
    "why_click": "You both like chai.",
    "worth_knowing": None,
    "icebreaker": ICEBREAKER,
}
"""What the trailer row holds after the editor accepts `DRAFT` for a date of `LINES`."""


class NoRisk:
    def score(self, text: str) -> float:
        return 0.0


def stub_guards() -> TurnGuards:
    return TurnGuards(OutputChecker(RegexPiiDetector()), NoRisk(), NoRisk())


def worker(llm) -> Deps:
    return Deps(Settings(_env_file=None), llm=llm, turn_guards=stub_guards())


NOUNS = "tea coffee rain mangoes trains cricket hiking novels jazz biryani monsoon".split()


def line(i: int) -> TurnOutput:
    """A date line that passes every guard and never repeats another."""
    return TurnOutput(
        inner_thought=f"private thought {i}",
        response=f"Honestly, {NOUNS[i % len(NOUNS)]} beats {NOUNS[(i + 7) % len(NOUNS)]} any day.",
        interest_delta=1,
        wants_to_end=False,
    )


class EditorMeanwhile(FakeLLM):
    """A scripted editor that first awaits `meanwhile()`: something another request does
    while the model writes."""

    def __init__(self, script, meanwhile) -> None:
        super().__init__(script)
        self._meanwhile = meanwhile

    async def generate_json(self, role, messages, schema, *, images=None):
        await self._meanwhile()
        return await super().generate_json(role, messages, schema, images=images)


def consents(mode: str) -> Consents:
    return Consents(photo_analysis=False, ai_mode=mode, watch_together=False)


async def insert_card(db, user_id: int, card: DateCard) -> int:
    """The user's next card version."""
    [(card_id,)] = await all_(
        db,
        "INSERT INTO date_cards (user_id, version, card, hash) VALUES (%(user)s, "
        "(SELECT coalesce(max(version), 0) + 1 FROM date_cards WHERE user_id = %(user)s), "
        "%(card)s, %(hash)s) RETURNING id",
        {"user": user_id, "card": Jsonb(card.model_dump()), "hash": card.hash},
    )
    return card_id


async def done_short_date(db, a: int, b: int, *, status: str = "done") -> int:
    """A short date between Asha (`a`) and Ravi (`b`) as the runner leaves it at its end:
    the eight `LINES`, the cards it ran on, and private inner thoughts."""
    card_a, card_b = await insert_card(db, a, ASHA), await insert_card(db, b, RAVI)
    spec = make_spec("short", Random(1), ASHA, RAVI)
    [(date_id,)] = await all_(
        db,
        "INSERT INTO dates (kind, user_a, user_b, scenario_id, spec, status, end_reason, "
        "card_a_id, card_b_id, ended_at) "
        "VALUES ('short', %s, %s, %s, %s, %s, 'max_turns', %s, %s, now()) RETURNING id",
        (a, b, spec.scenario_id, Jsonb(spec.model_dump(mode="json")), status, card_a, card_b),
    )
    for idx, text in enumerate(LINES):
        await db.execute(
            "INSERT INTO date_turns (date_id, idx, speaker, response, inner_thought) "
            "VALUES (%s, %s, %s, %s, %s)",
            (date_id, idx, "ab"[idx % 2], text, f"private thought {idx}"),
        )
    return date_id


async def insert_drop(db, user_id: int, *, prepared: bool, delivered: bool) -> int:
    [(drop_id,)] = await all_(
        db,
        "INSERT INTO drops (user_id, day, prepared_at, delivered_at) VALUES "
        "(%s, current_date, CASE WHEN %s THEN now() END, CASE WHEN %s THEN now() END) "
        "RETURNING id",
        (user_id, prepared, delivered),
    )
    return drop_id


async def insert_item(
    db,
    user: int,
    target: int,
    status: str,
    date_id: int | None,
    *,
    drop_id: int | None = None,
    days_old: int = 1,
) -> int:
    [(item_id,)] = await all_(
        db,
        "INSERT INTO drop_items (user_id, target_id, drop_id, status, date_id, created_at, "
        "expires_at) VALUES (%s, %s, %s, %s, %s, now() - make_interval(days => %s), "
        "now() + interval '6 days') RETURNING id",
        (user, target, drop_id, status, date_id, days_old),
    )
    return item_id


async def set_intent(db, actor: int, target: int, intent: str) -> None:
    await db.execute(
        "INSERT INTO pair_intents (actor_id, target_id, intent) VALUES (%s, %s, %s)",
        (actor, target, intent),
    )


async def item_of(db, item_id: int) -> tuple[str, int | None]:
    [row] = await all_(db, "SELECT status, date_id FROM drop_items WHERE id = %s", (item_id,))
    return row


async def created(db, item_id: int):
    [(created_at,)] = await all_(db, "SELECT created_at FROM drop_items WHERE id = %s", (item_id,))
    return created_at


async def item_order(db, user_id: int) -> list[int]:
    """The user's open items, newest first: the order the drop lists them in."""
    rows = await all_(
        db,
        "SELECT id FROM drop_items WHERE user_id = %s "
        "AND status IN ('preparing', 'plain', 'trailer') ORDER BY created_at DESC",
        (user_id,),
    )
    return [item_id for (item_id,) in rows]


async def trailer_row(db, date_id: int) -> tuple[dict, dict] | None:
    rows = await all_(db, "SELECT content, signals FROM trailers WHERE date_id = %s", (date_id,))
    return rows[0] if rows else None


async def flagged(db, date_id: int) -> list[int]:
    rows = await all_(
        db,
        "SELECT idx FROM date_turns WHERE date_id = %s AND flagged_invented ORDER BY idx",
        (date_id,),
    )
    return [idx for (idx,) in rows]


async def activity(db, user_id: int) -> list[tuple[str, dict]]:
    return await all_(
        db, "SELECT kind, payload FROM activity WHERE user_id = %s ORDER BY id", (user_id,)
    )


async def trailer_jobs(db) -> list[tuple]:
    return await all_(
        db,
        "SELECT payload, priority, dedupe_key FROM jobs "
        "WHERE kind = 'trailer.write' AND status IN ('queued', 'running') ORDER BY id",
    )


async def open_chat(db, a: int, b: int, icebreaker: str | None = None) -> int:
    [(match_id,)] = await all_(
        db,
        "INSERT INTO matches (user_a, user_b, status) VALUES (%s, %s, 'open') RETURNING id",
        (min(a, b), max(a, b)),
    )
    [(chat_id,)] = await all_(
        db,
        "INSERT INTO chats (match_id, icebreaker, status) VALUES (%s, %s, 'open') RETURNING id",
        (match_id, icebreaker),
    )
    return chat_id


async def chat_icebreaker(db, chat_id: int) -> str | None:
    [(icebreaker,)] = await all_(db, "SELECT icebreaker FROM chats WHERE id = %s", (chat_id,))
    return icebreaker
