"""Every profile write that changes the card queues a rebuild, once there is a card (A32)."""

import json

import pytest

from helpers import all_
from pebblin_core.persona.store import load_pet_peeves, load_prompts, load_quickfire

CONSENTS = {"photo_analysis": True, "ai_mode": "off", "watch_together": False}
BASICS = {
    "first_name": "Asha",
    "birth_date": "1998-07-14",
    "gender": "woman",
    "interested_in": ["man"],
    "age_min": 24,
    "age_max": 34,
    "max_km": 15,
}
OFF = {"on": False, "line": None}
PROMPTS = [{"prompt_id": i, "answer": "Rain. call 9876543210"} for i in list(load_prompts())[:3]]

# (method, path, body). "{tag}" and "{photo}" are the ids made by `owned`.
WRITES = {
    "basics": ("PUT", "/me/basics", BASICS),
    "location": ("PUT", "/me/location", {"city_id": "pune"}),
    "prompts and never-share": ("PUT", "/me/prompts", PROMPTS),
    "quickfire": (
        "PUT",
        "/me/quickfire",
        [{"pair_id": i, "choice": "left"} for i in list(load_quickfire())[:15]],
    ),
    "pet peeves": ("PUT", "/me/pet-peeves", list(load_pet_peeves())[:3]),
    "hot takes": ("PUT", "/me/hot-takes", ["Chai beats coffee"]),
    "dealbreakers": (
        "PUT",
        "/me/dealbreakers",
        {"kids": "open", "smoking": "no", "intent": "casual"},
    ),
    "topics": ("PUT", "/me/share", {"work": OFF, "family": OFF, "past_relationships": OFF}),
    "tag review": ("PATCH", "/me/tags/{tag}", {"status": "accepted"}),
    "tag added": ("POST", "/me/tags", {"tag_id": "chess"}),
    "interest photo deleted": ("DELETE", "/me/interest-photos/{photo}", None),
    "photo analysis off": ("PUT", "/me/consents", {**CONSENTS, "photo_analysis": False}),
}


def auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
async def owned(client, db, token, tmp_path) -> dict:
    """A consented user with a tag and an interest photo."""
    (await client.put("/me/consents", json=CONSENTS, headers=auth(token))).raise_for_status()
    [(uid,)] = await all_(db, "SELECT id FROM users")
    [(photo,)] = await all_(
        db,
        "INSERT INTO interest_photos (user_id, path) VALUES (%s, %s) RETURNING id",
        (uid, str(tmp_path / "gone")),
    )
    [(tag,)] = await all_(
        db,
        "INSERT INTO photo_tags (user_id, tag_id, status, source) "
        "VALUES (%s, 'cycling', 'suggested', 'photo') RETURNING id",
        (uid,),
    )
    return {"uid": uid, "photo": photo, "tag": tag}


async def write(client, token, owned, name: str) -> None:
    method, path, body = WRITES[name]
    response = await client.request(method, path.format(**owned), json=body, headers=auth(token))
    response.raise_for_status()


async def jobs(db) -> list:
    return await all_(db, "SELECT kind, payload, dedupe_key FROM jobs ORDER BY id")


@pytest.mark.parametrize("name", WRITES)
async def test_write_queues_card_and_vectors_when_a_card_exists(client, db, token, owned, name):
    uid = owned["uid"]
    await db.execute(
        "INSERT INTO date_cards (user_id, version, provisional, card, hash) "
        "VALUES (%s, 1, true, %s, 'h')",
        (uid, json.dumps({})),
    )

    await write(client, token, owned, name)

    assert await jobs(db) == [
        ("card.build", {"user_id": uid, "provisional": True}, f"card:{uid}"),
        ("vectors.refresh", {"user_id": uid}, f"vectors:{uid}"),
    ]


@pytest.mark.parametrize("name", WRITES)
async def test_write_queues_nothing_before_the_first_card(client, db, token, owned, name):
    await write(client, token, owned, name)

    assert await jobs(db) == []


async def test_write_behind_a_first_build_still_running_queues_another(client, db, token, owned):
    uid = owned["uid"]
    await db.execute(
        "INSERT INTO jobs (kind, payload, priority, status) VALUES ('card.build', %s, 22, 'running')",
        (json.dumps({"user_id": uid, "provisional": True}),),
    )

    await write(client, token, owned, "hot takes")

    assert [(kind, key) for kind, _, key in await jobs(db)] == [
        ("card.build", None),
        ("card.build", f"card:{uid}"),
        ("vectors.refresh", f"vectors:{uid}"),
    ]
