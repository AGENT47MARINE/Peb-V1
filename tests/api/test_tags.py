import pytest

from helpers import all_
from photo_fixtures import set_consents
from pebblin_core.taxonomy import load_taxonomy


def auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
async def me(client, db, token) -> int:
    await set_consents(client, token, True)
    return (await client.get("/me", headers=auth(token))).json()["id"]


async def suggest(db, user_id: int, tag: str) -> int:
    [(row_id,)] = await all_(
        db,
        "INSERT INTO photo_tags (user_id, tag_id, status, source) "
        "VALUES (%s, %s, 'suggested', 'photo') RETURNING id",
        (user_id, tag),
    )
    return row_id


async def my_tags(client, token) -> list[dict]:
    return (await client.get("/me/tags", headers=auth(token))).raise_for_status().json()


async def test_taxonomy_is_listed(client, token):
    response = await client.get("/taxonomy", headers=auth(token))

    assert response.status_code == 200
    assert [tag["id"] for tag in response.json()] == list(load_taxonomy())
    assert set(response.json()[0]) == {"id", "label", "category", "synonyms"}
    assert (await client.get("/taxonomy")).status_code == 401


async def test_one_chip_per_tag(client, db, token, me):
    first = await suggest(db, me, "cycling")
    await suggest(db, me, "cycling")  # the same thing seen in a second photo

    assert await my_tags(client, token) == [
        {
            "id": first,
            "tag_id": "cycling",
            "label": "Cycling",
            "category": "activity",
            "status": "suggested",
        }
    ]


@pytest.mark.parametrize("status", ["accepted", "rejected"])
async def test_review_applies_to_every_photo_with_the_tag(client, db, token, me, status):
    first = await suggest(db, me, "cycling")
    await suggest(db, me, "cycling")
    await suggest(db, me, "chess")

    response = await client.patch(f"/me/tags/{first}", headers=auth(token), json={"status": status})

    assert response.status_code == 200
    assert response.json()["status"] == status
    assert await all_(db, "SELECT tag_id, status FROM photo_tags ORDER BY id") == [
        ("cycling", status),
        ("cycling", status),
        ("chess", "suggested"),
    ]


async def test_review_takes_only_a_verdict(client, db, token, me):
    row_id = await suggest(db, me, "cycling")

    response = await client.patch(
        f"/me/tags/{row_id}", headers=auth(token), json={"status": "suggested"}
    )

    assert response.status_code == 422


async def test_add_a_tag_from_the_taxonomy(client, db, token, me):
    response = await client.post("/me/tags", headers=auth(token), json={"tag_id": "chess"})
    again = await client.post("/me/tags", headers=auth(token), json={"tag_id": "chess"})

    assert (response.status_code, again.status_code) == (201, 201)
    assert response.json() == again.json()
    assert response.json()["status"] == "accepted"
    assert await all_(db, "SELECT photo_id, tag_id, status, source FROM photo_tags") == [
        (None, "chess", "accepted", "manual")
    ]


async def test_a_tag_added_by_hand_outlives_photo_analysis(client, db, token, me):
    await suggest(db, me, "cycling")

    await client.post("/me/tags", headers=auth(token), json={"tag_id": "cycling"})
    await set_consents(client, token, False)

    assert [(t["tag_id"], t["status"]) for t in await my_tags(client, token)] == [
        ("cycling", "accepted")
    ]


async def test_unknown_tag_is_422(client, db, token, me):
    response = await client.post("/me/tags", headers=auth(token), json={"tag_id": "astrology"})

    assert response.status_code == 422
    assert await all_(db, "SELECT 1 FROM photo_tags") == []
