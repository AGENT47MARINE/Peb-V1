from datetime import date

import pytest
from psycopg.types.json import Jsonb

from helpers import all_
from pebblin_core.geo import snap
from pebblin_core.jobs import Priority, enqueue
from pebblin_core.llm.fake import FakeLLM
from pebblin_core.llm.types import Role
from pebblin_core.persona import build
from pebblin_core.persona.build import build_date_card, readiness
from pebblin_core.persona.store import add_never_share, set_field
from pebblin_core.guards.pii import PiiSpan

MUMBAI = snap(19.0760, 72.8777)
SUMMARY = "Easygoing, curious and a little dry."
QUICKFIRE = [{"pair_id": "plan_or_wing", "choice": "left"}]


@pytest.fixture
def fake_llm() -> FakeLLM:
    return FakeLLM([SUMMARY] * 5)


@pytest.fixture(autouse=True)
def today(monkeypatch):
    monkeypatch.setattr(build, "today", lambda: date(2026, 12, 24))


@pytest.fixture
async def uid(make_users) -> int:
    [user_id] = await make_users(
        1, first_name="Asha", birth_date=date(1998, 7, 14), h3_cell=MUMBAI.h3_cell
    )
    return user_id


async def fields(db, uid, **values) -> None:
    for path, value in values.items():
        await set_field(db, uid, path, value, "user")


async def secret(db, uid, value: str, kind: str = "org") -> None:
    await add_never_share(db, uid, [PiiSpan(value, kind, 0, len(value), True)])


def answers(*texts: str) -> list[dict]:
    ids = ["perfect_sunday", "argue_about", "looking_for", "green_flag"]
    return [{"prompt_id": i, "answer": t} for i, t in zip(ids, texts)]


async def tag(db, uid, tag_id: str, status: str) -> None:
    await db.execute(
        "INSERT INTO photo_tags (user_id, tag_id, status, source) VALUES (%s, %s, %s, 'photo')",
        (uid, tag_id, status),
    )


async def rows(db) -> list:
    return await all_(db, "SELECT version, provisional FROM date_cards ORDER BY version")


async def test_card_is_built_from_shareable_fields(db, uid, fake_llm):
    await fields(
        db,
        uid,
        prompts=answers("A slow breakfast"),
        quickfire=QUICKFIRE,
        pet_peeves=["late"],
        hot_takes=["Chai beats coffee"],
        dealbreakers={"kids": "open", "smoking": "no", "intent": "long_term"},
        style_notes=["Keep it short"],
    )
    await tag(db, uid, "cycling", "accepted")
    await tag(db, uid, "cycling", "accepted")
    await tag(db, uid, "hiking", "suggested")
    await tag(db, uid, "running", "rejected")
    await db.execute(
        "INSERT INTO interest_photos (user_id, path, status, caption) "
        "VALUES (%s, 'x', 'tagged', 'A shop sign reading Sharma Stores')",
        (uid,),
    )

    card = await build_date_card(db, uid, fake_llm, provisional=True)

    assert card.model_dump(exclude={"hash"}) == {
        "first_name": "Asha",
        "age_band": "25–29",
        "region": "Mumbai",
        "interests": ["Cycling"],
        "prompts": [{"question": "My perfect Sunday", "answer": "A slow breakfast"}],
        "quickfire": [{"left": "plan it", "right": "wing it", "choice": "left"}],
        "pet_peeves": ["Being late without saying so"],
        "hot_takes": ["Chai beats coffee"],
        "dealbreakers": {"kids": "open", "smoking": "no", "intent": "long_term"},
        "topics": {},
        "style_summary": SUMMARY,
        "style_notes": ["Keep it short"],
        "version": 1,
    }
    assert await rows(db) == [(1, True)]
    assert "Sharma" not in str(fake_llm.calls)


async def test_card_excludes_never_share_and_off_topics(db, uid, fake_llm):
    await secret(db, uid, "Infosys")
    await fields(
        db,
        uid,
        prompts=answers("Infosys canteen is great", "Pineapple on pizza", "INFOSYS'S people"),
        hot_takes=["infosys has the best chai", "Mornings are overrated"],
        topics={
            "work": {"on": True, "line": "Ask me about Infosys"},
            "family": {"on": False, "line": "Two loud sisters"},
            "past_relationships": {"on": True, "line": None},
        },
        style_notes=["Mention Infosys", "Keep it short"],
    )

    card = await build_date_card(db, uid, fake_llm, provisional=False)

    assert "infosys" not in card.model_dump_json().casefold()
    assert "infosys" not in str(fake_llm.calls).casefold()
    assert [p.answer for p in card.prompts] == ["Pineapple on pizza"]
    assert card.hot_takes == ["Mornings are overrated"]
    assert card.topics == {"work": "general", "past_relationships": "general"}
    assert card.style_notes == ["Keep it short"]
    assert "sisters" not in card.model_dump_json()


@pytest.mark.parametrize(
    "value,kind,answer",
    [
        ("9876543210", "phone", "ring 98765 43210 any time"),
        ("TCS", "org", "The TCS canteen is great"),
        ("Infosys Limited", "org", "I adore Infosys Limted"),
        # C2: a possessive is no way round the never-share list.
        ("Asha Zorvathi", "person", "Zorvathi's my surname, ask me why"),
        ("Asha Zorvathi", "person", "Zorvathi\u2019s kitchen is the best"),
    ],
    ids=["respaced", "short value", "fuzzy", "possessive", "curly possessive"],
)
async def test_card_drops_variants_of_a_secret(db, uid, fake_llm, value, kind, answer):
    await secret(db, uid, value, kind)
    await fields(db, uid, prompts=answers(answer, "Pineapple on pizza"))

    card = await build_date_card(db, uid, fake_llm, provisional=False)

    assert [p.answer for p in card.prompts] == ["Pineapple on pizza"]


async def test_short_secret_inside_another_word_is_kept(db, uid, fake_llm):
    await secret(db, uid, "Om", "person")
    await fields(db, uid, prompts=answers("Homemade food"))

    card = await build_date_card(db, uid, fake_llm, provisional=False)

    assert [p.answer for p in card.prompts] == ["Homemade food"]


async def test_summary_that_names_a_secret_is_left_out(db, uid):
    await secret(db, uid, "Infosys")

    card = await build_date_card(db, uid, FakeLLM(["Loves Infosys."]), provisional=False)

    assert card.style_summary == ""


async def test_summary_may_say_the_owners_first_name(db, uid):
    """C1: the summary check passes the owner's first name, like the rest of the card, so
    a never-share full name's first word is theirs to say."""
    await secret(db, uid, "Asha Zorvathi", "person")

    card = await build_date_card(db, uid, FakeLLM(["Asha is warm and dry."]), provisional=False)

    assert card.style_summary == "Asha is warm and dry."


async def test_style_summary_is_at_most_60_words(db, uid):
    card = await build_date_card(db, uid, FakeLLM(["so " * 80]), provisional=False)

    assert card.style_summary.split() == ["so"] * 60


async def test_card_hash_reuse_no_llm_call(db, uid, fake_llm):
    await fields(db, uid, prompts=answers("A slow breakfast"))
    first = await build_date_card(db, uid, fake_llm, provisional=True)

    again = await build_date_card(db, uid, fake_llm, provisional=False)

    assert again == first and len(fake_llm.calls) == 1
    assert await rows(db) == [(1, False)]  # the same card, no longer provisional

    await fields(db, uid, prompts=answers("A long walk"))
    changed = await build_date_card(db, uid, fake_llm, provisional=False)

    assert changed.version == 2 and changed.hash != first.hash
    assert len(fake_llm.calls) == 2


async def test_a_new_secret_rebuilds_the_card(db, uid):
    llm = FakeLLM(["Talks about Infosys.", "Cheerful."])
    await build_date_card(db, uid, llm, provisional=False)
    await secret(db, uid, "Infosys")

    card = await build_date_card(db, uid, llm, provisional=False)

    assert (card.version, card.style_summary) == (2, "Cheerful.")


async def test_style_prompt_gets_only_card_fields(db, uid, fake_llm):
    await secret(db, uid, "asha@example.com", "email")
    await fields(
        db,
        uid,
        prompts=answers("A slow breakfast"),
        quickfire=QUICKFIRE,
        hot_takes=["Chai beats coffee"],
        pet_peeves=["late"],
        topics={"work": {"on": False, "line": "I design apps"}},
    )

    await build_date_card(db, uid, fake_llm, provisional=False)

    [call] = fake_llm.calls
    assert call.role == Role.AGENT
    said = call.messages[-1]["content"]
    assert said == (
        "My perfect Sunday: A slow breakfast\n"
        "Quick-fire: prefers plan it over wing it\n"
        "Hot take: Chai beats coffee"
    )
    everything = str(call.messages)
    for private in ("asha@example.com", "I design apps", "Asha", MUMBAI.h3_cell, "1998"):
        assert private not in everything


@pytest.mark.parametrize(
    "born,band",
    [
        (date(2008, 12, 24), "18–24"),
        (date(2001, 12, 25), "18–24"),  # 25 tomorrow
        (date(2001, 12, 24), "25–29"),
        (date(1996, 12, 24), "30–34"),
        (date(1991, 12, 24), "35–40"),
        (date(1985, 12, 25), "35–40"),  # still 40
        (date(1985, 12, 24), "40+"),
    ],
)
async def test_age_band_uses_the_exact_age(db, uid, fake_llm, born, band):
    await db.execute("UPDATE users SET birth_date = %s", (born,))

    assert (await build_date_card(db, uid, fake_llm, provisional=False)).age_band == band


async def test_region_is_the_nearest_city(db, uid, fake_llm):
    await db.execute("UPDATE users SET h3_cell = %s", (snap(19.22, 72.98).h3_cell,))

    assert (await build_date_card(db, uid, fake_llm, provisional=False)).region == "Thane"


# Readiness


async def finish(db, uid) -> None:
    await db.execute(
        "UPDATE users SET consents = %s, gender = 'woman', interested_in = '{man}', "
        "age_min = 24, age_max = 34, max_km = 15 WHERE id = %s",
        (Jsonb({"photo_analysis": False}), uid),
    )
    await fields(
        db,
        uid,
        prompts=answers("a", "b", "c"),
        quickfire=QUICKFIRE * 15,
        dealbreakers={"kids": "open", "smoking": "no", "intent": "long_term"},
    )


async def test_readiness_names_everything_missing(db, make_users):
    [uid] = await make_users(1, first_name=None, ai_mode="scout")

    state = await readiness(db, uid)

    assert not state.ready
    assert state.missing == [
        "consents", "basics", "location", "prompts", "quickfire", "dealbreakers", "practice"
    ]


async def test_readiness_practice_required_unless_off(db, uid, make_users):
    await finish(db, uid)
    assert (await readiness(db, uid)).ready  # ai_mode defaults to off

    await db.execute("UPDATE users SET ai_mode = 'ask'")
    assert (await readiness(db, uid)).missing == ["practice"]

    [other] = await make_users()
    await db.execute(
        "INSERT INTO dates (kind, user_a, user_b, scenario_id, spec, status) "
        "VALUES ('practice', %s, %s, 'first_hello', '{}', 'running')",
        (uid, other),
    )
    assert (await readiness(db, uid)).missing == ["practice"]
    await db.execute("UPDATE dates SET status = 'done'")
    assert (await readiness(db, uid)).ready


async def test_readiness_needs_three_prompts(db, uid):
    await finish(db, uid)
    await fields(db, uid, prompts=answers("a", "b"))

    assert (await readiness(db, uid)).missing == ["prompts"]


# The worker job


async def test_worker_builds_the_card_from_the_job(pool, db, uid, settings, fake_llm):
    from pebblin_worker.handlers import Deps
    from pebblin_worker.main import run_once

    await enqueue(db, "card.build", {"user_id": uid, "provisional": True}, Priority.CARD_BUILD)

    assert await run_once(pool, Deps(settings, llm=fake_llm), "test")

    assert await all_(db, "SELECT status FROM jobs") == [("done",)]
    assert await rows(db) == [(1, True)]
