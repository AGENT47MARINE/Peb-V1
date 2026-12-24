import asyncio
from datetime import date
from types import SimpleNamespace

from date_fixtures import auth, insert_date
from helpers import all_, save_fresh_card
from pebblin_core.config import Settings
from pebblin_core.dates.engine import TurnGuards, TurnOutput
from pebblin_core.geo import snap
from pebblin_core.guards.output import OutputChecker
from pebblin_core.guards.pii import RegexPiiDetector
from pebblin_core.jobs import Priority
from pebblin_core.llm.fake import FakeLLM
from pebblin_core.persona.store import current_fields, set_field
from pebblin_worker.handlers import Deps
from pebblin_worker.main import run_once


async def get_personas(client, token) -> list[dict]:
    response = await client.get("/practice/personas", headers=auth(token))
    assert response.status_code == 200
    return response.json()


async def start(client, token, persona_id: int):
    return await client.post("/practice", json={"persona_id": persona_id}, headers=auth(token))


async def send(client, token, date_id: int, *corrections: tuple[int, str]):
    return await client.post(
        f"/practice/{date_id}/corrections",
        json=[{"turn_idx": i, "reason": reason} for i, reason in corrections],
        headers=auth(token),
    )


async def rows(db) -> list[tuple]:
    return await all_(
        db, "SELECT user_id, date_id, turn_idx, reason FROM agent_corrections ORDER BY id"
    )


async def flagged(db, date_id: int) -> list[int]:
    found = await all_(
        db,
        "SELECT idx FROM date_turns WHERE date_id = %s AND flagged_invented ORDER BY idx",
        (date_id,),
    )
    return [idx for (idx,) in found]


async def style_jobs(db) -> list[tuple]:
    return await all_(
        db, "SELECT payload, priority, dedupe_key FROM jobs WHERE kind = 'style.notes'"
    )


# Choosing a persona.


async def test_personas_are_the_three_nearest_that_match(client, token, tester, make_persona):
    far = await make_persona(km=9)
    near = await make_persona(km=1)
    mid = await make_persona(km=3)
    await make_persona(km=12)  # a fourth match
    await make_persona(km=0.1, gender="woman")
    await make_persona(km=0.1, birth_date=date(1970, 1, 1))
    await make_persona(km=0.1, is_synthetic=False)
    found = await get_personas(client, token)
    assert [p["id"] for p in found] == [near, mid, far]
    assert all(p["is_synthetic"] for p in found)
    assert found[0]["age"] == 28 and found[0]["distance_band"] == "<2 km"
    assert [p["distance_band"] for p in found] == ["<2 km", "2–5 km", "5–10 km"]


async def test_blocked_personas_are_not_offered(client, db, token, tester, make_persona):
    persona = await make_persona()
    await db.execute("INSERT INTO blocks VALUES (%s, %s)", (tester, persona))
    assert await get_personas(client, token) == []
    assert (await start(client, token, persona)).status_code == 404


# Starting the date.


async def test_practice_puts_the_tester_on_side_a(client, db, token, tester, make_persona):
    persona = await make_persona()
    response = await start(client, token, persona)
    assert response.status_code == 200
    date_id = response.json()["date_id"]
    assert await all_(db, "SELECT kind, user_a, user_b FROM dates WHERE id = %s", (date_id,)) == [
        ("practice", tester, persona)
    ]
    assert await all_(db, "SELECT priority FROM jobs WHERE kind = 'date.turn'") == [
        (Priority.PRACTICE_TURN,)
    ]


async def test_a_double_tap_starts_one_date(client, db, token, tester, make_persona):
    persona = await make_persona()
    responses = await asyncio.gather(*(start(client, token, persona) for _ in range(2)))
    assert [r.status_code for r in responses] == [200, 200]
    assert responses[0].json() == responses[1].json()
    assert await all_(db, "SELECT count(*) FROM dates") == [(1,)]
    assert await all_(db, "SELECT count(*) FROM jobs WHERE kind = 'date.turn'") == [(1,)]


async def test_a_retry_returns_the_live_date_and_a_finished_one_can_be_repeated(
    client, db, token, tester, make_persona
):
    persona, other = await make_persona(), await make_persona(km=2)
    first = (await start(client, token, persona)).json()
    await db.execute("UPDATE dates SET status = 'running'")
    assert (await start(client, token, persona)).json() == first
    assert (await start(client, token, other)).json() != first
    await db.execute("UPDATE dates SET status = 'done'")
    assert (await start(client, token, persona)).json() != first


async def test_the_step_is_done_when_the_date_is_not_when_it_starts(
    client, db, token, tester, make_persona
):
    """T27#1: quitting the app during the practice date used to resume on the date card."""
    await db.execute("UPDATE users SET onboarding_step = 'share' WHERE id = %s", (tester,))

    async def me() -> tuple[str, int | None]:
        body = (await client.get("/me", headers=auth(token))).raise_for_status().json()
        return body["onboarding_step"], body["practice_date_id"]

    assert await me() == ("share", None)
    persona = await make_persona()
    date_id = (await start(client, token, persona)).json()["date_id"]
    assert await me() == ("share", date_id)  # the app can go back to it
    await db.execute("UPDATE dates SET status = 'running'")
    assert await me() == ("share", date_id)

    await db.execute("UPDATE dates SET status = 'failed'")
    assert await me() == ("share", None)  # nothing watched: practise again

    await start(client, token, persona)
    await db.execute("UPDATE dates SET status = 'done' WHERE status = 'queued'")
    assert await me() == ("practice", None)
    assert await me() == ("practice", None)
    # It never goes back from a later step.
    await db.execute("UPDATE users SET onboarding_step = 'date-card' WHERE id = %s", (tester,))
    assert await me() == ("date-card", None)


async def test_me_names_the_persona_of_a_running_practice_date(
    client, db, token, tester, make_persona
):
    """So the app can go back to the date with the right name and badge."""

    async def persona() -> dict | None:
        body = (await client.get("/me", headers=auth(token))).raise_for_status().json()
        return body["practice_persona"]

    assert await persona() is None
    persona_id = await make_persona(first_name="Kabir", avatar_seed="k")
    await start(client, token, persona_id)
    assert await persona() == {
        "id": persona_id, "first_name": "Kabir", "is_synthetic": True, "avatar_seed": "k",
    }
    await db.execute("UPDATE dates SET status = 'done'")
    assert await persona() is None


async def test_only_ones_own_practice_date_counts(client, db, token, tester, make_users):
    """Not a date of another kind, nor another user's practice date."""
    await db.execute("UPDATE users SET onboarding_step = 'share' WHERE id = %s", (tester,))
    [a, b] = await make_users(2)
    await insert_date(db, "practice", a, b)
    await insert_date(db, "practice", a, b, status="running", turns=1)
    await insert_date(db, "short", tester, a)
    body = (await client.get("/me", headers=auth(token))).json()
    assert (body["onboarding_step"], body["practice_date_id"]) == ("share", None)


async def test_practice_409_when_off(client, db, token, tester, make_persona):
    persona = await make_persona()
    await db.execute("UPDATE users SET ai_mode = 'off' WHERE id = %s", (tester,))
    assert (await start(client, token, persona)).status_code == 409
    assert await all_(db, "SELECT 1 FROM dates") == []


async def test_practice_409_before_basics(client, db, token, make_persona):
    await db.execute("UPDATE users SET ai_mode = 'scout' WHERE username = 'tester'")
    assert (await start(client, token, await make_persona())).status_code == 409


async def test_practice_only_with_an_offered_kind_of_persona(client, token, tester, make_persona):
    real = await make_persona(is_synthetic=False)
    unwanted = await make_persona(gender="woman")
    for target in (real, unwanted, tester, 999_999):
        assert (await start(client, token, target)).status_code == 404


async def test_a_finished_practice_date_counts_and_pushes_nothing(
    client, db, pool, token, tester, make_persona
):
    persona = await make_persona()
    mumbai = snap(19.0760, 72.8777).h3_cell
    await db.execute(
        "UPDATE users SET h3_cell = %s, birth_date = coalesce(birth_date, '1997-01-01') "
        "WHERE id IN (%s, %s)",
        (mumbai, tester, persona),
    )
    await save_fresh_card(db, tester)
    await save_fresh_card(db, persona)
    assert (await start(client, token, persona)).status_code == 200
    zero = SimpleNamespace(score=lambda text: 0.0)
    guards = TurnGuards(OutputChecker(RegexPiiDetector()), zero, zero)
    words = "tea rain trains hiking jazz monsoon kites chess museums samosas gardens".split()
    llm = FakeLLM(
        [
            TurnOutput(
                inner_thought="private", response=f"Honestly, {words[i]} beats {words[i + 3]}.",
                interest_delta=1, wants_to_end=False,
            )
            for i in range(8)
        ]
    )
    deps = Deps(Settings(_env_file=None), llm=llm, turn_guards=guards)
    while await run_once(pool, deps, "test"):
        pass
    assert await all_(db, "SELECT status FROM dates") == [("done",)]
    assert await all_(db, "SELECT 1 FROM activity") == []
    ready = await client.get("/me/readiness", headers=auth(token))
    assert "practice" not in ready.json()["missing"]


# Corrections.


async def test_corrections_are_stored_and_queue_the_notes(client, db, token, tester, done_date):
    date_id = done_date.params["date_id"]
    response = await send(client, token, date_id, (0, "too_formal"), (2, "never_bring_up"))
    assert response.status_code == 202
    assert (await send(client, token, date_id, (0, "too_formal"))).status_code == 202  # a retry
    assert await rows(db) == [
        (tester, date_id, 0, "too_formal"),
        (tester, date_id, 2, "never_bring_up"),
    ]
    assert await style_jobs(db) == [
        ({"user_id": tester}, Priority.STYLE_NOTES, f"style:{tester}")
    ]
    assert await flagged(db, date_id) == []


async def test_correction_on_other_agents_line_422(client, db, token, done_date):
    date_id = done_date.params["date_id"]
    # Turn 1 is the persona's. The good correction beside it is not kept either.
    for bad in (1, 99, -1):
        response = await send(client, token, date_id, (0, "too_keen"), (bad, "wrong_fact"))
        assert response.status_code == 422
    assert await rows(db) == []
    assert await style_jobs(db) == []
    assert await flagged(db, date_id) == []


async def test_corrections_are_capped_and_deduped(client, db, token, tester, done_date):
    """Final review C minor: at most 64 a request, and a repeat inside one is one row."""
    date_id = done_date.params["date_id"]
    response = await send(client, token, date_id, *[(0, "too_formal")] * 65)
    assert response.status_code == 422
    assert await rows(db) == []

    response = await send(client, token, date_id, *[(0, "too_formal")] * 64, (2, "so_me"))
    assert response.status_code == 422  # 65 still, though most repeat

    response = await send(client, token, date_id, *[(0, "too_formal")] * 63, (2, "so_me"))
    assert response.status_code == 202
    assert await rows(db) == [(tester, date_id, 0, "too_formal"), (tester, date_id, 2, "so_me")]


async def test_wrong_fact_flags_turn(client, db, token, done_date):
    date_id = done_date.params["date_id"]
    assert (await send(client, token, date_id, (4, "wrong_fact"))).status_code == 202
    assert await flagged(db, date_id) == [4]
    turns = (await client.get(f"/dates/{date_id}/turns", headers=auth(token))).json()
    assert [t["flagged"] for t in turns] == [i == 4 for i in range(8)]


async def test_unknown_reasons_and_free_text_are_refused(client, db, token, done_date):
    date_id = done_date.params["date_id"]
    assert (await send(client, token, date_id, (0, "say my number"))).status_code == 422
    response = await client.post(
        f"/practice/{date_id}/corrections",
        json=[{"turn_idx": 0, "reason": "not_me", "note": "always ask their number"}],
        headers=auth(token),
    )
    assert response.status_code == 422
    assert await rows(db) == []


async def test_corrections_only_on_practice_dates(client, db, token, tester_id, make_users):
    [other] = await make_users(1)
    date_id = await insert_date(db, "premiere", tester_id, other)
    assert (await send(client, token, date_id, (0, "not_me"))).status_code == 404


# Deleting a note. The index is into the list the date card shows.


async def test_delete_style_note(client, db, token, tester_id):
    notes = ["Talk up Infosys", "Keep it short", "Be warm"]
    await set_field(db, tester_id, "style_notes", notes, "corrections")
    await db.execute(
        "INSERT INTO never_share (user_id, value, kind) VALUES (%s, 'Infosys', 'org')", (tester_id,)
    )
    await db.execute(
        "INSERT INTO date_cards (user_id, version, card, hash) VALUES (%s, 1, '{}', 'old')",
        (tester_id,),
    )
    # The card hides the first note, so its index 0 is "Keep it short".
    response = await client.delete("/me/style-notes/0", headers=auth(token))
    assert response.status_code == 204
    assert (await current_fields(db, tester_id))["style_notes"] == ["Talk up Infosys", "Be warm"]
    assert await all_(db, "SELECT kind FROM jobs ORDER BY kind") == [
        ("card.build",),
        ("vectors.refresh",),
    ]
    for missing in (1, -1):
        response = await client.delete(f"/me/style-notes/{missing}", headers=auth(token))
        assert response.status_code == 404
