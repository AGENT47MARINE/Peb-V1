"""Developer routes (only with `dev_mode`), and deleting a user's data."""

import asyncio
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace

import psycopg
import pytest
from psycopg.types.json import Jsonb

from access_cases import ACCESS_CASES, AccessCase, Owned, check_access, unregistered_routes
from date_fixtures import auth, user_id_of
from drops_helpers import (
    activity,
    axis,
    blocked,
    insert_date,
    insert_drop,
    insert_item,
    insert_trailer,
    items_of,
    make_person,
    open_chat,
    set_intent,
)
from helpers import TEST_DSN, all_
from pebblin_api.routes import dev as dev_routes
from pebblin_core.activity import push
from pebblin_core.deletion import delete_user_data, remove_photo_files
from pebblin_core.photos.store import save_photo

DEV_ROUTES = [
    ("POST", "/dev/drop/refresh"),
    ("POST", "/dev/reset-day"),
    ("POST", "/dev/synthetic/1/interested"),
    ("DELETE", "/dev/me"),
]
DEV_ACCESS_CASES = [
    # Any signed-in developer may make any AI persona interested in themselves.
    AccessCase("POST", "/dev/synthetic/{user_id}/interested", "dev_persona", scope="any_user"),
]


@pytest.fixture
async def dev_token(dev_client) -> str:
    response = await dev_client.post("/auth/signup", json={"username": "dev", "pin": "4321"})
    return response.raise_for_status().json()["token"]


@pytest.fixture
async def dev_user(db, dev_token) -> int:
    """The developer as an onboarded tester: Tess, seeking men, scouting."""
    uid = await user_id_of(db, "dev")
    await db.execute(
        "UPDATE users SET first_name = 'Tess', birth_date = '1997-03-02', gender = 'woman', "
        "interested_in = '{man}', age_min = 20, age_max = 40, max_km = 50, ai_mode = 'scout', "
        "geo = ST_SetSRID(ST_MakePoint(72.8777, 19.0760), 4326)::geography, "
        "onboarding_complete = true WHERE id = %s",
        (uid,),
    )
    await db.execute(
        "INSERT INTO user_vectors (user_id, self_vec, seek_vec) VALUES (%s, %s, %s)",
        (uid, axis(0), axis(0)),
    )
    return uid


@pytest.fixture
async def dev_persona(db, make_users, dev_token) -> Owned:
    persona = await make_person(make_users, db, "Arun", is_synthetic=True)
    return Owned(dev_token, {"user_id": persona})


async def test_dev_routes_404_when_not_dev(client, token):
    for method, path in DEV_ROUTES:
        response = await client.request(method, path, headers=auth(token))
        assert response.status_code == 404, path
        assert (await client.request(method, path)).status_code == 404, path


async def test_dev_interest_on_real_tester_403(dev_client, db, make_users, dev_user):
    real = await make_person(make_users, db, "Ravi")
    persona = await make_person(make_users, db, "Arun", is_synthetic=True)
    token = (await dev_client.post("/auth/login", json={"username": "dev", "pin": "4321"})).json()
    headers = auth(token["token"])

    refused = await dev_client.post(f"/dev/synthetic/{real}/interested", headers=headers)
    assert refused.status_code == 403
    assert await all_(db, "SELECT count(*) FROM pair_intents") == [(0,)]
    missing = await dev_client.post("/dev/synthetic/999999/interested", headers=headers)
    assert missing.status_code == 404

    response = await dev_client.post(f"/dev/synthetic/{persona}/interested", headers=headers)

    assert response.status_code == 200 and response.json() == {"chat_id": None}
    assert await all_(db, "SELECT actor_id, target_id, intent FROM pair_intents") == [
        (persona, dev_user, "interested")
    ]
    assert await activity(db, dev_user) == [("liked_you", {"user_id": persona})]
    likes = (await dev_client.get("/likes-you", headers=headers)).json()["items"]
    assert [card["person"]["user_id"] for card in likes] == [persona]


async def test_dev_interest_opens_a_chat_when_she_is_interested(dev_client, db, make_users,
                                                                dev_user, dev_token):
    persona = await make_person(make_users, db, "Arun", is_synthetic=True)
    d = await insert_date(db, dev_user, persona)
    await insert_trailer(db, d)
    card = await insert_item(db, dev_user, persona, "trailer", date_id=d)
    await set_intent(db, dev_user, persona, "interested")

    response = await dev_client.post(f"/dev/synthetic/{persona}/interested",
                                     headers=auth(dev_token))

    assert response.json()["chat_id"] is not None
    assert (await items_of(db, dev_user))[persona][0] == "acted"
    assert card


async def test_dev_param_routes_have_access_cases(dev_client, dev_persona, request):
    app = dev_client._transport.app
    assert unregistered_routes(app, ACCESS_CASES + DEV_ACCESS_CASES) == set()
    other = await dev_client.post("/auth/signup", json={"username": "other", "pin": "1234"})
    for case in DEV_ACCESS_CASES:
        await check_access(dev_client, case, request.getfixturevalue(case.owner_fixture),
                           other.json()["token"])


async def test_dev_refresh_delivers_now(dev_client, db, make_users, dev_user, dev_token):
    personas = {await make_person(make_users, db, name, is_synthetic=True)
                for name in ("Arun", "Bala")}
    # A real tester who suits the developer best: never picked by the shortcut (spec 7).
    ravi = await make_person(make_users, db, "Ravi")
    other_tester = await make_person(make_users, db, "Kiran")
    card = await insert_item(db, ravi, await make_person(make_users, db, "Meera", gender="woman",
                                                         interested_in=("man",), vectors=False))
    before = await all_(db, "SELECT * FROM drop_items WHERE user_id = ANY(%s) ORDER BY id",
                        ([ravi, other_tester],))

    response = await dev_client.post("/dev/drop/refresh", headers=auth(dev_token))

    assert response.json() == {"added": 2}
    drop = (await dev_client.get("/drop", headers=auth(dev_token))).json()
    assert {i["person"]["user_id"] for i in drop["items"]} == personas
    assert {i["kind"] for i in drop["items"]} == {"plain"}  # at once: the dates still run
    after = await all_(db, "SELECT * FROM drop_items WHERE user_id = ANY(%s) ORDER BY id",
                       ([ravi, other_tester],))
    assert after == before and len(after) == 1 and after[0][0] == card
    assert await all_(db, "SELECT count(*) FROM dates WHERE %s IN (user_a, user_b) "
                      "OR %s IN (user_a, user_b)", (ravi, other_tester)) == [(0,)]
    [(drop_id,)] = await all_(db, "SELECT id FROM drops WHERE delivered_at IS NOT NULL")
    assert await activity(db, dev_user) == [("drop_ready", {"drop_id": drop_id})]
    assert len(await all_(db, "SELECT id FROM dates WHERE status = 'queued'")) == 2

    again = await dev_client.post("/dev/drop/refresh", headers=auth(dev_token))
    assert again.json() == {"added": 0}  # no AI persona left to add


async def test_dev_refresh_locks_nothing_after_telling(pool, db, make_users):
    """Each left-over drop is delivered in its own transaction: having told the user of one,
    it held their activity lock while it waited for a card of the next, against `locks`."""
    tess, a, b = await make_users(3, ai_mode="scout", onboarding_complete=True)
    first = await insert_drop(db, tess, day=date.today() - timedelta(days=2), delivered=False)
    await insert_item(db, tess, a, drop_id=first)
    second = await insert_drop(db, tess, day=date.today() - timedelta(days=1), delivered=False)
    d = await insert_date(db, tess, b, status="running")
    card = await insert_item(db, tess, b, "preparing", drop_id=second, date_id=d)

    async with pool.connection() as holder, pool.connection() as api:
        async with holder.transaction():
            await holder.execute("SELECT 1 FROM drop_items WHERE id = %s FOR UPDATE", (card,))
            refreshing = asyncio.create_task(
                dev_routes.refresh_drop(SimpleNamespace(id=tess), api)
            )
            assert await blocked(db, api, refreshing)
            await asyncio.wait_for(push(holder, tess, "liked_you", {}), 5)
        await refreshing

    told = [payload["drop_id"] for kind, payload in await activity(db, tess)
            if kind == "drop_ready"]
    assert told == [first, second]


async def test_dev_refresh_holds_the_users_row_for_every_delivery(
    pool, db, make_users, monkeypatch
):
    """A commit gives the lock up. Without it, two of one user's refreshes could each hold
    rows the other waits for."""
    [tess] = await make_users(1, ai_mode="scout", onboarding_complete=True)
    for days in (2, 1):
        await insert_drop(db, tess, day=date.today() - timedelta(days=days), delivered=False)
    real, free = dev_routes.drops.deliver, []

    async def deliver(conn, drop_id, now):
        rows = await all_(
            db, "SELECT id FROM users WHERE id = %s FOR NO KEY UPDATE SKIP LOCKED", (tess,)
        )
        free.append(bool(rows))
        return await real(conn, drop_id, now)

    monkeypatch.setattr(dev_routes.drops, "deliver", deliver)
    async with pool.connection() as api:
        await dev_routes.refresh_drop(SimpleNamespace(id=tess), api)

    assert free == [False, False, False]  # the two left over, and today's


async def test_dev_reset_day(dev_client, db, make_users, dev_user, dev_token):
    persona = await make_person(make_users, db, "Arun", is_synthetic=True)
    today = await insert_drop(db, dev_user)
    card = await insert_item(db, dev_user, persona, drop_id=today)
    yesterday = await insert_drop(db, dev_user, day=date.today() - timedelta(days=1))

    response = await dev_client.post("/dev/reset-day", headers=auth(dev_token))

    assert response.status_code == 204
    assert await all_(db, "SELECT id FROM drops") == [(yesterday,)]
    assert await all_(db, "SELECT status, drop_id FROM drop_items WHERE id = %s", (card,)) == [
        ("expired", None)
    ]
    refreshed = await dev_client.post("/dev/drop/refresh", headers=auth(dev_token))
    assert refreshed.json() == {"added": 1}  # a whole new drop: Arun again


async def test_dev_delete_me(dev_client, db, dev_user, dev_token, tmp_path, monkeypatch):
    app = dev_client._transport.app
    app.state.settings = app.state.settings.model_copy(update={"data_dir": tmp_path})
    photo = Path(save_photo(app.state.settings, b"photo"))
    await db.execute(
        "INSERT INTO profile_photos (user_id, path, position) VALUES (%s, %s, 0)",
        (dev_user, str(photo)),
    )
    removed_after_commit = []
    real = dev_routes.remove_photo_files

    def remove(user_id, paths):
        # The rows are gone for everyone by the time the files go.
        with psycopg.connect(TEST_DSN) as other:
            gone = other.execute(
                "SELECT count(*) = 0 FROM users WHERE id = %s", (user_id,)
            ).fetchone()[0]
        removed_after_commit.append(gone)
        real(user_id, paths)

    monkeypatch.setattr(dev_routes, "remove_photo_files", remove)
    response = await dev_client.delete("/dev/me", headers=auth(dev_token))

    assert response.status_code == 204
    assert removed_after_commit == [True]
    assert not photo.exists()
    assert await all_(db, "SELECT count(*) FROM users WHERE id = %s", (dev_user,)) == [(0,)]
    assert (await dev_client.get("/me", headers=auth(dev_token))).status_code == 401


# --- delete_user_data ---


async def _references(db, user_id: int, ids: dict[str, list[int]]) -> dict[str, int]:
    """Rows anywhere that still name the user: each foreign key to `users`, and the ids
    kept in jobs, activity and reports without one."""
    found = {}
    fks = await all_(
        db,
        "SELECT cl.relname, a.attname FROM pg_constraint c "
        "JOIN pg_class cl ON cl.oid = c.conrelid "
        "JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = ANY(c.conkey) "
        "WHERE c.contype = 'f' AND c.confrelid = 'users'::regclass",
    )
    assert len(fks) > 20  # the check covers every table that points at users
    for table, column in fks:
        [(n,)] = await all_(db, f"SELECT count(*) FROM {table} WHERE {column} = %s", (user_id,))
        found[f"{table}.{column}"] = n
    text = {name: [str(i) for i in values] for name, values in ids.items()}
    [(found["jobs"],)] = await all_(
        db,
        "SELECT count(*) FROM jobs WHERE payload->>'user_id' = %(u)s OR payload->>'other' = %(u)s "
        "OR payload->>'persona' = %(u)s OR payload->>'date_id' = ANY(%(dates)s)",
        {"u": str(user_id), **text},
    )
    [(found["activity"],)] = await all_(
        db,
        "SELECT count(*) FROM activity WHERE payload->>'user_id' = %(u)s "
        "OR payload->>'chat_id' = ANY(%(chats)s) OR payload->>'date_id' = ANY(%(dates)s)",
        {"u": str(user_id), **text},
    )
    [(found["abuse_reports"],)] = await all_(
        db,
        "SELECT count(*) FROM abuse_reports WHERE (target_kind = 'user' AND target_id = %s) "
        "OR (target_kind = 'message' AND target_id = ANY(%s)) "
        "OR (target_kind = 'recap' AND target_id = ANY(%s))",
        (user_id, ids["messages"], ids["dates"]),
    )
    for table in ("dates", "chats", "messages"):
        [(found[table],)] = await all_(
            db, f"SELECT count(*) FROM {table} WHERE id = ANY(%s)", (ids[table],)
        )
    return {name: n for name, n in found.items() if n}


async def test_delete_user_data_leaves_no_rows_or_files(db, make_users, settings, tmp_path):
    settings = settings.model_copy(update={"data_dir": tmp_path})
    tess = await make_person(make_users, db, "Tess", gender="woman", interested_in=("man",))
    ravi = await make_person(make_users, db, "Ravi")
    kiran = await make_person(make_users, db, "Kiran")  # a bystander
    files = [Path(save_photo(settings, b"photo")) for _ in range(2)]
    keep = Path(save_photo(settings, b"Kiran's photo"))
    await db.execute("INSERT INTO sessions VALUES ('t1', %s, now() + interval '1 day')", (tess,))
    await db.execute("INSERT INTO pin_attempts (user_id) VALUES (%s)", (tess,))
    await db.execute(
        "INSERT INTO profile_photos (user_id, path, position) VALUES (%s, %s, 0), (%s, %s, 0)",
        (tess, str(files[0]), kiran, str(keep)),
    )
    [(photo_id,)] = await all_(
        db, "INSERT INTO interest_photos (user_id, path) VALUES (%s, %s) RETURNING id",
        (tess, str(files[1])),
    )
    await db.execute(
        "INSERT INTO photo_tags (user_id, photo_id, tag_id, status, source) "
        "VALUES (%s, %s, 'cricket', 'accepted', 'photo')", (tess, photo_id),
    )
    await db.execute(
        "INSERT INTO persona_fields (user_id, path, value, source) VALUES (%s, 'hot_takes', "
        "'[\"chai\"]', 'user')", (tess,),
    )
    await db.execute("INSERT INTO never_share (user_id, value, kind) VALUES (%s, 'X', 'org')",
                     (tess,))
    await db.execute(
        "INSERT INTO date_cards (user_id, version, card, hash) VALUES (%s, 1, '{}', 'h')", (tess,)
    )
    drop_id = await insert_drop(db, tess)
    await insert_item(db, tess, ravi, drop_id=drop_id)
    await insert_item(db, ravi, tess)
    await insert_item(db, kiran, ravi)  # stays
    await set_intent(db, tess, ravi, "interested")
    await set_intent(db, ravi, tess, "interested")
    await set_intent(db, kiran, ravi, "interested")  # stays
    chat = await open_chat(db, tess, ravi)
    [(message,)] = await all_(
        db, "INSERT INTO messages (chat_id, sender_id, body) VALUES (%s, %s, 'hi') RETURNING id",
        (chat, ravi),
    )
    await db.execute("INSERT INTO blocks VALUES (%s, %s)", (kiran, tess))
    await db.execute(
        "INSERT INTO abuse_reports (reporter_id, target_kind, target_id, reason) VALUES "
        "(%s, 'user', %s, 'r'), (%s, 'message', %s, 'r'), (%s, 'user', %s, 'r')",
        (kiran, tess, tess, message, kiran, ravi),
    )
    d = await insert_date(db, tess, ravi)
    await insert_trailer(db, d)
    await db.execute(
        "INSERT INTO agent_corrections (user_id, date_id, turn_idx, reason) "
        "VALUES (%s, %s, 0, 'too_keen')", (tess, d),
    )
    await db.execute(
        "INSERT INTO premiere_sessions (date_id, mode, invited_by, status) "
        "VALUES (%s, 'solo', %s, 'done')", (d, ravi),
    )
    await db.execute(
        "INSERT INTO reactions (date_id, turn_idx, user_id, kind) VALUES (%s, 0, %s, 'love')",
        (d, ravi),
    )
    await db.execute("INSERT INTO recaps (date_id, moments) VALUES (%s, '[]')", (d,))
    await db.execute(
        "INSERT INTO abuse_reports (reporter_id, target_kind, target_id, reason) VALUES "
        "(%s, 'recap', %s, 'r')", (ravi, d),
    )
    await db.execute(
        "INSERT INTO premiere_finishes (date_id, user_id) VALUES (%s, %s), (%s, %s)",
        (d, tess, d, ravi),
    )
    await db.execute(
        "INSERT INTO premiere_reviews (date_id, default_moments) VALUES (%s, '{0}')", (d,)
    )
    for kind, payload in (("liked_you", {"user_id": tess}), ("chat_opened", {"chat_id": chat}),
                          ("trailer_ready", {"item_id": 0, "date_id": d})):
        await db.execute("INSERT INTO activity (user_id, kind, payload) VALUES (%s, %s, %s)",
                         (ravi, kind, Jsonb(payload)))
    await db.execute("INSERT INTO activity (user_id, kind) VALUES (%s, 'drop_ready')", (tess,))
    await db.execute("INSERT INTO activity (user_id, kind, payload) VALUES (%s, 'liked_you', %s)",
                     (ravi, Jsonb({"user_id": kiran})))  # stays
    for kind, payload in (("card.build", {"user_id": tess}),
                          ("synthetic.decide", {"persona": ravi, "other": tess}),
                          ("trailer.write", {"date_id": d}),
                          ("vectors.refresh", {"user_id": kiran})):  # the last one stays
        await db.execute("INSERT INTO jobs (kind, payload, priority) VALUES (%s, %s, 1)",
                         (kind, Jsonb(payload)))
    ids = {"dates": [d], "chats": [chat], "messages": [message]}
    assert await _references(db, tess, ids)  # the check sees what is there

    paths = await delete_user_data(db, settings, tess)

    assert await _references(db, tess, ids) == {}
    # The files go only once the rows' deletion has committed (final review B minor).
    assert sorted(paths) == sorted(str(f) for f in files)
    assert all(f.exists() for f in files)
    remove_photo_files(tess, paths)
    assert not any(f.exists() for f in files)
    assert keep.exists()
    assert await all_(db, "SELECT id FROM users ORDER BY id") == [(ravi,), (kiran,)]
    assert await all_(db, "SELECT count(*) FROM drop_items WHERE user_id = %s", (kiran,)) == [(1,)]
    assert await all_(db, "SELECT kind FROM jobs") == [("vectors.refresh",)]
    assert await all_(db, "SELECT payload FROM activity") == [({"user_id": kiran},)]
    assert await all_(db, "SELECT target_id FROM abuse_reports") == [(ravi,)]
    assert await delete_user_data(db, settings, tess) == []  # nothing left: no error


async def test_delete_user_data_survives_a_deadlock(pool, db, make_users, settings, tmp_path):
    """Final review B minor: a delivery holds the user's drop and then writes their
    activity, which needs the user row the deletion holds. Postgres breaks the deadlock by
    failing the deletion, which tries again and then deletes everything."""
    settings = settings.model_copy(update={"data_dir": tmp_path})
    tess = await make_person(make_users, db, "Tess")
    drop_id = await insert_drop(db, tess, delivered=False)

    async with pool.connection() as delivery, pool.connection() as conn:
        await delivery.execute("SELECT 1 FROM drops WHERE id = %s FOR UPDATE", (drop_id,))
        deletion = asyncio.create_task(delete_user_data(conn, settings, tess))
        assert await blocked(db, conn, deletion)  # waits on the drop, holding the user row
        # The delivery's `drop_ready` push: it waits on the user row, and then the deadlock.
        await delivery.execute(
            "INSERT INTO activity (user_id, kind) VALUES (%s, 'drop_ready')", (tess,)
        )
        await delivery.commit()
        assert await deletion == []
        await conn.commit()

    assert await all_(db, "SELECT count(*) FROM users WHERE id = %s", (tess,)) == [(0,)]
    assert await all_(db, "SELECT count(*) FROM activity") == [(0,)]

