import asyncio
from datetime import UTC, date, datetime

import pytest

from helpers import all_
from pebblin_core.geo import load_cities, snap
from pebblin_core.matching.modes import Consents

LAT, LON = 12.935223, 77.624482
CONSENTS = {"photo_analysis": True, "ai_mode": "scout", "watch_together": True}
BASICS = {
    "first_name": "Asha",
    "birth_date": "1998-07-14",
    "gender": "woman",
    "interested_in": ["man", "nonbinary"],
    "age_min": 24,
    "age_max": 34,
    "max_km": 15,
}


def auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def put(client, token, path, body):
    return client.put(f"/me/{path}", json=body, headers=auth(token))


@pytest.fixture
async def consented(client, token):
    """The token of a user who has set their consents."""
    (await put(client, token, "consents", CONSENTS)).raise_for_status()
    return token


@pytest.fixture
def changes(monkeypatch) -> list:
    """What the consent handlers were told, with two handlers registered."""
    seen = []

    def recorder(name):
        async def handler(conn, user_id, old, new):
            [(saved,)] = await all_(conn, "SELECT ai_mode FROM users WHERE id = %s", (user_id,))
            seen.append((name, old, new, saved))

        return handler

    monkeypatch.setattr(
        "pebblin_core.matching.modes.CONSENT_HANDLERS", [recorder("one"), recorder("two")]
    )
    return seen


async def step(client, token) -> str | None:
    return (await client.get("/me", headers=auth(token))).json()["onboarding_step"]


# Consents


async def test_consents_are_stored(client, db, token):
    response = await put(client, token, "consents", CONSENTS)
    assert response.status_code == 200
    assert response.json() == CONSENTS
    assert await all_(db, "SELECT consents, ai_mode, watch_together FROM users") == [
        ({"photo_analysis": True}, "scout", True)
    ]
    assert await step(client, token) == "consents"


async def test_me_says_whether_photo_analysis_is_on(client, db, token):
    async def seen() -> bool:
        return (await client.get("/me", headers=auth(token))).json()["photo_analysis"]

    assert await seen() is False  # not asked yet
    for on in (True, False):
        body = {"photo_analysis": on, "ai_mode": "scout", "watch_together": True}
        (await client.put("/me/consents", json=body, headers=auth(token))).raise_for_status()
        assert await seen() is on


async def test_watch_together_forced_off_when_ai_off(client, db, token):
    response = await put(client, token, "consents", {**CONSENTS, "ai_mode": "off"})
    assert response.json() == {**CONSENTS, "ai_mode": "off", "watch_together": False}
    assert await all_(db, "SELECT ai_mode, watch_together FROM users") == [("off", False)]


@pytest.mark.parametrize(
    "body",
    [{**CONSENTS, "ai_mode": "always"}, {"ai_mode": "scout", "watch_together": True}],
)
async def test_bad_consents_422(client, db, token, body):
    assert (await put(client, token, "consents", body)).status_code == 422
    assert await all_(db, "SELECT consents FROM users") == [({},)]


async def test_every_handler_hears_each_change_and_only_changes(client, token, changes):
    for body in (CONSENTS, CONSENTS, {**CONSENTS, "ai_mode": "off"}):
        (await put(client, token, "consents", body)).raise_for_status()
    before = Consents(photo_analysis=False, ai_mode="off", watch_together=False)
    first = Consents(**CONSENTS)
    second = Consents(photo_analysis=True, ai_mode="off", watch_together=False)
    assert changes == [
        ("one", before, first, "scout"),
        ("two", before, first, "scout"),
        ("one", first, second, "off"),
        ("two", first, second, "off"),
    ]


async def test_failing_handler_undoes_the_change(client, db, token, monkeypatch):
    async def broken(conn, user_id, old, new):
        raise RuntimeError("handler failed")

    monkeypatch.setattr("pebblin_core.matching.modes.CONSENT_HANDLERS", [broken])
    with pytest.raises(RuntimeError, match="handler failed"):
        await put(client, token, "consents", CONSENTS)
    assert await all_(db, "SELECT consents, ai_mode FROM users") == [({}, "off")]


# The consents-first gate


@pytest.mark.parametrize(
    "path,body", [("basics", BASICS), ("location", {"lat": LAT, "lon": LON})]
)
async def test_onboarding_before_consents_409(client, db, token, path, body):
    assert (await put(client, token, path, body)).status_code == 409
    assert await all_(db, "SELECT first_name, h3_cell, onboarding_step FROM users") == [
        (None, None, None)
    ]


async def test_new_routes_need_a_session(client):
    for path, body in (("consents", CONSENTS), ("basics", BASICS), ("location", {"lat": 1, "lon": 1})):
        assert (await client.put(f"/me/{path}", json=body)).status_code == 401
    assert (await client.get("/cities")).status_code == 401


async def test_onboarding_step_advances_and_never_goes_back(client, consented):
    assert (await put(client, consented, "basics", BASICS)).status_code == 200
    assert await step(client, consented) == "basics"
    await put(client, consented, "location", {"lat": LAT, "lon": LON})
    assert await step(client, consented) == "location"
    await put(client, consented, "basics", BASICS)
    await put(client, consented, "consents", {**CONSENTS, "ai_mode": "ask"})
    assert await step(client, consented) == "location"


# Basics


async def test_basics_are_stored(client, db, consented):
    assert (await put(client, consented, "basics", BASICS)).status_code == 200
    columns = ", ".join(BASICS)
    stored = {**BASICS, "birth_date": date(1998, 7, 14)}
    assert await all_(db, f"SELECT {columns} FROM users") == [tuple(stored.values())]
    assert await all_(db, "SELECT birth_year FROM users") == [(1998,)]


async def test_emoji_first_name_kept(client, db, consented):
    await put(client, consented, "basics", {**BASICS, "first_name": "Asha 🌸"})
    assert await all_(db, "SELECT first_name FROM users") == [("Asha 🌸",)]


@pytest.mark.parametrize("name", ["अ", "🌸" * 30])
async def test_first_name_counts_characters(client, consented, name):
    assert (await put(client, consented, "basics", {**BASICS, "first_name": name})).status_code == 200


async def basics_on(client, clock, today: str, birth_date: str) -> int:
    """The status of sending `birth_date` on `today`, as a user who signs up that day."""
    clock.now = datetime.fromisoformat(today).replace(tzinfo=UTC)
    signup = await client.post("/auth/signup", json={"username": "teen", "pin": "4321"})
    token = signup.json()["token"]
    (await put(client, token, "consents", CONSENTS)).raise_for_status()
    return (await put(client, token, "basics", {**BASICS, "birth_date": birth_date})).status_code


@pytest.mark.parametrize(
    "today,birth_date,status",
    [
        ("2027-01-15T12:00", "2009-01-15", 200),  # 18th birthday today
        ("2027-01-15T12:00", "2009-01-16", 422),  # 18th birthday tomorrow
        ("2027-01-15T12:00", "2009-12-31", 422),  # turns 18 later this year
        ("2027-01-15T23:59", "2009-01-16", 422),  # the date counts, not the hour
        ("2027-02-28T12:00", "2008-02-29", 200),  # 18 (19 on 1 March)
        ("2026-02-28T12:00", "2008-02-29", 422),  # no 29 February: still 17
        ("2026-03-01T12:00", "2008-02-29", 200),
    ],
)
async def test_must_be_18_today(client, db, frozen_time, today, birth_date, status):
    assert await basics_on(client, frozen_time, today, birth_date) == status
    saved = date.fromisoformat(birth_date) if status == 200 else None
    assert await all_(db, "SELECT birth_date FROM users") == [(saved,)]


@pytest.mark.parametrize(
    "bad",
    [
        {"first_name": ""},
        {"first_name": "   "},
        {"first_name": "a" * 31},
        {"first_name": "a\u0000b"},
        {"birth_date": "1899-12-31"},
        {"birth_date": "2001-02-29"},
        {"birth_date": "1998-13-01"},
        {"birth_date": "14-07-1998"},
        {"birth_date": "1998-07-14T00:00:00"},
        {"birth_date": 900000000},
        {"birth_date": None},
        {"gender": "other"},
        {"interested_in": []},
        {"interested_in": ["woman", "other"]},
        {"age_min": 17},
        {"age_max": 100},
        {"age_min": 30, "age_max": 29},
        {"max_km": 0},
        {"max_km": 101},
    ],
    ids=str,
)
async def test_bad_basics_422(client, db, consented, bad):
    assert (await put(client, consented, "basics", {**BASICS, **bad})).status_code == 422
    assert await all_(db, "SELECT first_name FROM users") == [(None,)]


async def test_basics_limits_accepted(client, consented):
    body = {**BASICS, "age_min": 18, "age_max": 99, "max_km": 100}
    assert (await put(client, consented, "basics", body)).status_code == 200


# Location


async def stored_location(db) -> tuple:
    [row] = await all_(db, "SELECT h3_cell, ST_Y(geo::geometry), ST_X(geo::geometry) FROM users")
    return row


async def test_raw_coords_not_stored(client, db, consented):
    response = await put(client, consented, "location", {"lat": LAT, "lon": LON})
    assert response.status_code == 204
    cell, lat, lon = await stored_location(db)
    expected = snap(LAT, LON, 7)
    assert cell == expected.h3_cell
    assert (lat, lon) == pytest.approx((expected.lat, expected.lon))
    assert lat != LAT and lon != LON
    [(row,)] = await all_(db, "SELECT to_jsonb(users)::text FROM users")
    assert str(LAT) not in row and str(LON) not in row


async def test_city_location(client, db, consented):
    assert (await put(client, consented, "location", {"city_id": "mumbai"})).status_code == 204
    city = load_cities()["mumbai"]
    assert (await stored_location(db))[0] == snap(city.lat, city.lon).h3_cell


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"lat": LAT},
        {"lat": 91, "lon": 0},
        {"lat": 0, "lon": 181},
        {"city_id": "atlantis"},
        {"lat": LAT, "lon": LON, "city_id": "mumbai"},
    ],
    ids=str,
)
async def test_bad_location_422(client, db, consented, body):
    assert (await put(client, consented, "location", body)).status_code == 422
    assert (await stored_location(db))[0] is None


async def move(client, token, city_id) -> int:
    return (await put(client, token, "location", {"city_id": city_id})).status_code


async def test_third_location_change_429(client, db, consented, frozen_time):
    assert await move(client, consented, "mumbai") == 204
    frozen_time.advance(hours=1)
    assert await move(client, consented, "delhi") == 204
    assert await move(client, consented, "pune") == 429
    assert (await stored_location(db))[0] == snap(*_centre("delhi")).h3_cell
    frozen_time.advance(hours=23, seconds=-1)
    assert await move(client, consented, "pune") == 429
    frozen_time.advance(seconds=1)  # the first change is now 24 hours old
    assert await move(client, consented, "pune") == 204
    assert await move(client, consented, "mumbai") == 429


def _centre(city_id):
    city = load_cities()[city_id]
    return city.lat, city.lon


async def test_sending_the_same_cell_again_is_not_a_change(client, consented):
    for city_id in ("mumbai", "mumbai", "mumbai", "delhi"):
        assert await move(client, consented, city_id) == 204


async def test_parallel_changes_cannot_pass_the_limit(client, consented):
    cities = ["mumbai", "delhi", "pune", "jaipur", "surat", "kochi"]
    statuses = await asyncio.gather(*(move(client, consented, city) for city in cities))
    assert sorted(statuses) == [204] * 2 + [429] * 4


async def test_dev_mode_has_no_location_limit(dev_client):
    signup = await dev_client.post("/auth/signup", json={"username": "dev", "pin": "4321"})
    token = signup.json()["token"]
    await put(dev_client, token, "consents", CONSENTS)
    for city_id in ("mumbai", "delhi", "pune", "jaipur"):
        assert await move(dev_client, token, city_id) == 204


async def test_cities(client, token):
    response = await client.get("/cities", headers=auth(token))
    assert response.status_code == 200
    cities = response.json()
    assert len(cities) == len(load_cities())
    assert {"id": "bengaluru", "name": "Bengaluru", "lat": 12.9716, "lon": 77.5946} in cities
