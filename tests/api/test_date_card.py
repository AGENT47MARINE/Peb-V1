import json

import pytest

from helpers import all_
from pebblin_api.routes.me import LATEST_CARD
from pebblin_core.jobs import Priority

CARD = {
    "first_name": "Asha",
    "age_band": "25–29",
    "region": "Mumbai",
    "interests": [],
    "prompts": [],
    "quickfire": [],
    "pet_peeves": [],
    "hot_takes": [],
    "dealbreakers": {},
    "topics": {},
    "style_summary": "Cheerful.",
    "style_notes": [],
    "version": 1,
    "hash": "h",
}
CONSENTS = {"photo_analysis": False, "ai_mode": "off", "watch_together": False}


def auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
async def uid(client, db, token) -> int:
    (await client.put("/me/consents", json=CONSENTS, headers=auth(token))).raise_for_status()
    [(user_id,)] = await all_(db, "SELECT id FROM users")
    return user_id


async def add_card(db, uid, version: int, summary: str) -> None:
    await db.execute(
        "INSERT INTO date_cards (user_id, version, card, hash) VALUES (%s, %s, %s, 'h')",
        (uid, version, json.dumps({**CARD, "version": version, "style_summary": summary})),
    )


async def make_ready(db) -> None:
    await db.execute(
        "UPDATE users SET first_name = 'Asha', birth_date = '1998-07-14', gender = 'woman', "
        "interested_in = '{man}', age_min = 24, age_max = 34, max_km = 15, h3_cell = 'x'"
    )
    await db.execute(
        "INSERT INTO persona_fields (user_id, path, value, source) "
        "SELECT id, f.path, f.value::jsonb, 'user' FROM users, "
        "(VALUES ('prompts', '[1, 2, 3]'), ('quickfire', %s), ('dealbreakers', '{}')) "
        "AS f(path, value)",
        (json.dumps([1] * 15),),
    )


async def jobs(db) -> list:
    return await all_(db, "SELECT kind, payload, priority, dedupe_key FROM jobs ORDER BY id")


@pytest.mark.parametrize("missing", ["birth_date", "first_name", "gender"])
async def test_a_build_before_basics_is_refused(client, db, token, uid, missing):
    """T16#1: it used to answer 202, and the job then died on the missing birth date."""
    await make_ready(db)
    await db.execute(f"UPDATE users SET {missing} = NULL")

    response = await client.post(
        "/me/date-card/build", json={"provisional": False}, headers=auth(token)
    )

    assert response.status_code == 409
    assert response.json() == {"detail": "Finish your basics first"}
    assert await jobs(db) == []


async def test_card_build_runs_in_worker_not_api(client, db, token, uid):
    await make_ready(db)
    for _ in range(2):
        response = await client.post(
            "/me/date-card/build", json={"provisional": True}, headers=auth(token)
        )
        assert response.status_code == 202

    assert await jobs(db) == [
        ("card.build", {"user_id": uid, "provisional": True}, Priority.CARD_BUILD, f"card:{uid}")
    ]
    assert await all_(db, "SELECT 1 FROM date_cards") == []  # tests/api/test_no_llm_in_api.py


async def test_latest_card_or_404_while_building(client, db, token, uid):
    async def get():
        return await client.get("/me/date-card", headers=auth(token))

    await make_ready(db)
    assert (await get()).status_code == 404
    await add_card(db, uid, 1, "Old.")
    await add_card(db, uid, 2, "New.")
    assert (await get()).json() == {**CARD, "version": 2, "style_summary": "New."}

    await client.post("/me/date-card/build", json={"provisional": False}, headers=auth(token))
    assert (await get()).status_code == 404  # not the card that is being replaced
    await db.execute("UPDATE jobs SET status = 'done'")
    assert (await get()).status_code == 200


async def test_a_dead_build_is_told_apart_from_one_still_running(client, db, token, uid):
    """T16#2: both used to be a 404, so the app waited for ever on a dead build."""
    await make_ready(db)

    async def get():
        return await client.get("/me/date-card", headers=auth(token))

    async def build():
        body = {"provisional": False}
        response = await client.post("/me/date-card/build", json=body, headers=auth(token))
        assert response.status_code == 202

    async def end_as(status: str) -> None:
        await db.execute(
            "UPDATE jobs SET status = %s, updated_at = now() WHERE status = 'running'", (status,)
        )

    await add_card(db, uid, 1, "Before the build.")
    await build()
    assert (await get()).status_code == 404  # queued
    await db.execute("UPDATE jobs SET status = 'running'")
    assert (await get()).status_code == 404

    # Dead: the older card is not the one that was asked for.
    await end_as("dead")
    failed = await get()
    assert failed.status_code == 409
    assert failed.json() == {
        "detail": "We couldn't write your date card. Try again.", "state": "failed"
    }

    await build()  # the dead job does not hold the new one off, though it has the same key
    assert await all_(db, "SELECT status, dedupe_key FROM jobs ORDER BY id") == [
        ("dead", f"card:{uid}"), ("queued", f"card:{uid}"),
    ]
    assert (await get()).status_code == 404
    await db.execute("UPDATE jobs SET status = 'running' WHERE status = 'queued'")
    await add_card(db, uid, 2, "Rebuilt.")
    await end_as("done")
    assert (await get()).json()["style_summary"] == "Rebuilt."


async def test_a_card_newer_than_the_dead_build_is_shown(client, db, token, uid):
    """Another build, already running when the dead one was queued, finished after it."""
    await make_ready(db)
    await client.post("/me/date-card/build", json={"provisional": False}, headers=auth(token))
    await db.execute("UPDATE jobs SET status = 'dead', updated_at = now()")
    await add_card(db, uid, 1, "Newer.")
    response = await client.get("/me/date-card", headers=auth(token))
    assert response.status_code == 200
    assert response.json()["style_summary"] == "Newer."


async def test_another_users_dead_build_is_not_mine(client, db, token, uid, make_users):
    [other] = await make_users(1)
    await db.execute(
        "INSERT INTO jobs (kind, payload, priority, status) VALUES ('card.build', %s, 22, 'dead')",
        (json.dumps({"user_id": other, "provisional": False}),),
    )
    assert (await client.get("/me/date-card", headers=auth(token))).status_code == 404


async def test_readiness_route(client, token):
    response = await client.get("/me/readiness", headers=auth(token))

    assert response.json() == {
        "ready": False,
        "missing": ["consents", "basics", "location", "prompts", "quickfire", "dealbreakers"],
    }


async def test_confirm_409_until_ready(client, db, token, uid):
    response = await client.post("/me/date-card/confirm", headers=auth(token))

    assert response.status_code == 409
    assert await jobs(db) == []
    assert await all_(db, "SELECT onboarding_complete FROM users") == [(False,)]


async def test_confirm_completes_onboarding_and_queues_the_first_drop(client, db, token, uid):
    await make_ready(db)

    for _ in range(2):
        response = await client.post("/me/date-card/confirm", headers=auth(token))
        assert response.status_code == 204

    assert await jobs(db) == [
        ("vectors.refresh", {"user_id": uid}, Priority.VECTORS_REFRESH, f"vectors:{uid}"),
        ("drop.first", {"user_id": uid}, Priority.DROP_PREP, f"first-drop:{uid}"),
    ]
    assert await all_(db, "SELECT onboarding_complete, onboarding_step FROM users") == [
        (True, "date-card")
    ]


async def test_date_card_routes_need_a_session(client, db):
    assert (await client.get("/me/readiness")).status_code == 401
    assert (await client.get("/me/date-card")).status_code == 401
    assert (await client.post("/me/date-card/build", json={"provisional": True})).status_code == 401
    assert (await client.post("/me/date-card/confirm")).status_code == 401


async def test_the_card_lookup_reads_only_the_users_builds(db, uid):
    """The app polls the route every 3 s, and finished jobs are never purged: it must not
    read them all to find one user's builds."""
    await db.execute(
        "INSERT INTO jobs (kind, payload, priority, status) SELECT "
        "CASE WHEN n % 2 = 0 THEN 'card.build' ELSE 'date.turn' END, "
        "jsonb_build_object('user_id', n), 0, 'done' FROM generate_series(1000, 6000) n"
    )
    await db.execute("ANALYZE jobs")

    plan = "\n".join(row for (row,) in await all_(db, f"EXPLAIN {LATEST_CARD}", {"user": uid}))

    assert "jobs_card_builds" in plan and "Seq Scan on jobs" not in plan
