import io
import warnings
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
import pytest
from PIL import Image

from helpers import TEST_DSN, all_
from photo_fixtures import picture, set_consents, upload
from webp import webp_bomb, webp_decoders  # noqa: F401  (fixture)


def auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


async def signup(client, username: str) -> str:
    response = await client.post("/auth/signup", json={"username": username, "pin": "1234"})
    return response.raise_for_status().json()["token"]


async def user_id(client, token: str) -> int:
    return (await client.get("/me", headers=auth(token))).json()["id"]


async def step(client, token: str) -> str | None:
    return (await client.get("/me", headers=auth(token))).json()["onboarding_step"]


def stored_files(data_dir: Path) -> set[str]:
    return {str(path) for path in data_dir.rglob("*") if path.is_file()}


@pytest.fixture
async def consented(client, token, tmp_data_dir, nsfw_fake):
    """The token of a user who has allowed photo analysis."""
    await set_consents(client, token, True)
    return token


# Profile photos


async def test_profile_upload_stores_a_reencoded_photo(client, db, consented, tmp_data_dir, nsfw_fake):
    response = await upload(client, consented, "profile-photos")

    assert response.status_code == 201
    [(photo_id, path, position)] = await all_(db, "SELECT id, path, position FROM profile_photos")
    assert response.json() == {"id": photo_id, "url": f"/photos/{Path(path).stem}"}
    assert position == 0
    assert stored_files(tmp_data_dir) == {path}
    assert Image.open(path).format == "WEBP"
    assert nsfw_fake.seen == [Path(path).read_bytes()]
    assert await step(client, consented) == "profile-photos"

    served = await client.get(response.json()["url"], headers=auth(consented))
    assert served.status_code == 200
    assert served.headers["content-type"] == "image/webp"
    assert served.content == Path(path).read_bytes()


async def test_nsfw_profile_photo_rejected(client, db, consented, tmp_data_dir, nsfw_fake):
    nsfw_fake.flagged = True

    response = await upload(client, consented, "profile-photos")

    assert response.status_code == 422
    assert response.json() == {"detail": "This photo can't be used"}
    assert await all_(db, "SELECT 1 FROM profile_photos") == []
    assert stored_files(tmp_data_dir) == set()
    assert await step(client, consented) == "consents"


KINDS = ["profile-photos", "interest-photos"]
MB = 1024 * 1024
TOO_LARGE = "That photo is too large. Try a smaller one."
NOT_A_PHOTO = "That file isn't a photo we can read"


def image_bytes(format: str, size=(32, 24), mode="RGB") -> bytes:
    out = io.BytesIO()
    Image.new(mode, size).save(out, format)
    return out.getvalue()


@pytest.mark.parametrize("kind", KINDS)
async def test_a_huge_picture_in_a_small_file_is_refused(client, consented, tmp_data_dir, kind):
    data = image_bytes("PNG", (10_000, 10_000), mode="1")
    assert len(data) < MB

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        response = await upload(client, consented, kind, data)

    assert response.status_code == 422
    assert response.json() == {"detail": TOO_LARGE}
    assert [w for w in caught if w.category is Image.DecompressionBombWarning] == []
    assert stored_files(tmp_data_dir) == set()


@pytest.mark.parametrize("kind", KINDS)
async def test_a_webp_with_a_huge_canvas_is_refused_unopened(
    client, consented, tmp_data_dir, webp_decoders, kind
):
    response = await upload(client, consented, kind, webp_bomb(16_000))

    assert response.status_code == 422
    assert response.json() == {"detail": TOO_LARGE}
    assert webp_decoders == []
    assert stored_files(tmp_data_dir) == set()


@pytest.mark.parametrize("kind", KINDS)
async def test_a_gif_is_refused(client, consented, tmp_data_dir, kind):
    response = await upload(client, consented, kind, image_bytes("GIF"))

    assert response.status_code == 422
    assert stored_files(tmp_data_dir) == set()


@pytest.mark.parametrize("kind", KINDS)
async def test_an_oversized_body_is_refused_before_it_is_read(app, client, tmp_data_dir, kind):
    sent = []

    async def body():
        for _ in range(20):
            sent.append(1)
            yield bytes(MB)

    # Signed out: the size is refused before anything else looks at the request.
    response = await client.post(
        f"/me/{kind}",
        content=body(),
        headers={
            "Content-Type": "multipart/form-data; boundary=x",
            "Content-Length": str(20 * MB),
        },
    )

    assert response.status_code == 413
    assert sent == []


@pytest.mark.parametrize("declared", [None, "100"], ids=["no length", "false length"])
@pytest.mark.parametrize("kind", KINDS)
async def test_a_body_that_hides_its_size_is_cut_off(
    client, consented, tmp_data_dir, kind, declared
):
    sent = []

    async def body():
        yield b'--x\r\nContent-Disposition: form-data; name="file"; filename="p.jpg"\r\n\r\n'
        for _ in range(100):
            sent.append(1)
            yield bytes(MB)
        yield b"\r\n--x--\r\n"

    headers = {**auth(consented), "Content-Type": "multipart/form-data; boundary=x"}
    if declared:
        headers["Content-Length"] = declared
    response = await client.post(f"/me/{kind}", content=body(), headers=headers)

    assert response.status_code == 413
    assert len(sent) == 11  # it stopped at the first chunk past the cap
    assert stored_files(tmp_data_dir) == set()


@pytest.mark.parametrize("kind", KINDS)
async def test_the_byte_cap_is_for_the_photo_itself(app, client, consented, tmp_data_dir, kind):
    data = picture()
    app.state.settings = app.state.settings.model_copy(update={"max_photo_bytes": len(data) - 1})
    response = await upload(client, consented, kind, data)
    assert response.status_code == 413
    assert stored_files(tmp_data_dir) == set()

    app.state.settings = app.state.settings.model_copy(update={"max_photo_bytes": len(data)})
    assert (await upload(client, consented, kind, data)).status_code == 201


async def test_the_pixel_cap_comes_from_settings(app, client, consented, tmp_data_dir):
    app.state.settings = app.state.settings.model_copy(update={"max_photo_pixels": 32 * 24 - 1})
    response = await upload(client, consented, "profile-photos")
    assert (response.status_code, response.json()) == (422, {"detail": TOO_LARGE})


@pytest.mark.parametrize("kind", KINDS)
async def test_a_file_that_is_not_an_image_is_refused(client, consented, tmp_data_dir, kind):
    response = await upload(client, consented, kind, b"%PDF-1.7 not a photo")

    assert response.status_code == 422
    assert response.json() == {"detail": NOT_A_PHOTO}
    assert stored_files(tmp_data_dir) == set()


async def test_at_most_three_profile_photos(client, db, consented, tmp_data_dir):
    ids = []
    for _ in range(3):
        ids.append((await upload(client, consented, "profile-photos")).raise_for_status().json()["id"])

    response = await upload(client, consented, "profile-photos")

    assert response.status_code == 409
    assert len(stored_files(tmp_data_dir)) == 3

    # A deleted photo frees a place, and positions stay in upload order.
    await client.delete(f"/me/profile-photos/{ids[0]}", headers=auth(consented))
    (await upload(client, consented, "profile-photos")).raise_for_status()
    assert await all_(db, "SELECT position FROM profile_photos ORDER BY id") == [(1,), (2,), (3,)]


async def test_profile_upload_needs_consents_first(client, token, tmp_data_dir, nsfw_fake):
    response = await upload(client, token, "profile-photos")

    assert response.status_code == 409
    assert stored_files(tmp_data_dir) == set()


# Interest photos


async def test_interest_upload_403_without_consent(client, db, token, tmp_data_dir):
    assert (await upload(client, token, "interest-photos")).status_code == 403  # never asked

    await set_consents(client, token, False)
    assert (await upload(client, token, "interest-photos")).status_code == 403

    assert await all_(db, "SELECT 1 FROM interest_photos") == []
    assert await all_(db, "SELECT 1 FROM jobs") == []
    assert stored_files(tmp_data_dir) == set()


@pytest.fixture
def reencoded(monkeypatch) -> list:
    """What the routes asked to have decoded."""
    calls = []

    def spy(data, **limits):
        calls.append(data)
        return data

    monkeypatch.setattr("pebblin_api.routes.photos.reencode", spy)
    return calls


async def test_interest_upload_decodes_nothing_without_consent(
    client, token, tmp_data_dir, reencoded
):
    assert (await upload(client, token, "interest-photos")).status_code == 403
    await set_consents(client, token, False)
    assert (await upload(client, token, "interest-photos")).status_code == 403

    assert reencoded == []


async def test_consent_switched_off_during_an_upload_still_refuses_it(
    client, db, consented, tmp_data_dir, monkeypatch
):
    def switch_off_then_decode(data, **limits):
        with psycopg.connect(TEST_DSN, autocommit=True) as conn:
            conn.execute("""UPDATE users SET consents = '{"photo_analysis": false}'""")
        return data

    monkeypatch.setattr("pebblin_api.routes.photos.reencode", switch_off_then_decode)

    assert (await upload(client, consented, "interest-photos")).status_code == 403
    assert await all_(db, "SELECT 1 FROM interest_photos") == []
    assert stored_files(tmp_data_dir) == set()


async def test_interest_upload_enqueues_tagging(client, db, consented, tmp_data_dir):
    response = await upload(client, consented, "interest-photos")

    assert response.status_code == 201
    [(photo_id, path, status)] = await all_(db, "SELECT id, path, status FROM interest_photos")
    assert response.json() == {"id": photo_id, "url": f"/photos/{Path(path).stem}"}
    assert status == "pending"
    assert await all_(db, "SELECT kind, payload, priority, dedupe_key FROM jobs") == [
        ("photo.tag", {"photo_id": photo_id}, 20, f"tag:{photo_id}")
    ]


async def test_at_most_six_interest_photos_and_three_complete_the_step(
    client, consented, tmp_data_dir
):
    for n in range(1, 7):
        (await upload(client, consented, "interest-photos")).raise_for_status()
        assert await step(client, consented) == ("consents" if n < 3 else "interest-photos")

    response = await upload(client, consented, "interest-photos")

    assert response.status_code == 409
    assert len(stored_files(tmp_data_dir)) == 6


# Consent


async def add_tag(db, owner: int, photo_id: int | None, tag: str, source: str) -> None:
    await db.execute(
        "INSERT INTO photo_tags (user_id, photo_id, tag_id, status, source) "
        "VALUES (%s, %s, %s, 'accepted', %s)",
        (owner, photo_id, tag, source),
    )


async def test_switching_consent_off_deletes_photos_and_tags(
    client, db, consented, tmp_data_dir
):
    other = await signup(client, "other")
    await set_consents(client, other, True)
    me, them = await user_id(client, consented), await user_id(client, other)
    (await upload(client, consented, "profile-photos")).raise_for_status()
    mine = (await upload(client, consented, "interest-photos")).raise_for_status().json()["id"]
    theirs = (await upload(client, other, "interest-photos")).raise_for_status().json()["id"]
    await add_tag(db, me, mine, "cycling", "photo")
    await add_tag(db, me, None, "hiking", "photo")
    await add_tag(db, me, None, "chess", "manual")
    await add_tag(db, them, theirs, "baking", "photo")
    kept = await all_(
        db,
        "SELECT path FROM profile_photos UNION ALL "
        "SELECT path FROM interest_photos WHERE user_id = %s",
        (them,),
    )

    await set_consents(client, consented, False)

    assert await all_(db, "SELECT id FROM interest_photos") == [(theirs,)]
    assert await all_(db, "SELECT tag_id FROM photo_tags ORDER BY tag_id") == [
        ("baking",),
        ("chess",),
    ]
    assert len(await all_(db, "SELECT 1 FROM profile_photos")) == 1
    assert stored_files(tmp_data_dir) == {path for (path,) in kept}


async def test_switching_consent_on_enqueues_pending_photos(client, db, token):
    await set_consents(client, token, False)
    me = await user_id(client, token)
    rows = await all_(
        db,
        "INSERT INTO interest_photos (user_id, path, status) "
        "VALUES (%s, 'a', 'pending'), (%s, 'b', 'tagged') RETURNING id",
        (me, me),
    )
    pending = rows[0][0]

    await set_consents(client, token, True)
    await set_consents(client, token, True)  # no change, nothing more to do

    assert await all_(db, "SELECT kind, payload, priority, dedupe_key FROM jobs") == [
        ("photo.tag", {"photo_id": pending}, 20, f"tag:{pending}")
    ]


# Deleting


@pytest.mark.parametrize(
    ("kind", "table"), [("profile-photos", "profile_photos"), ("interest-photos", "interest_photos")]
)
async def test_delete_removes_the_row_and_the_file(client, db, consented, tmp_data_dir, kind, table):
    photo = (await upload(client, consented, kind)).raise_for_status().json()
    if kind == "interest-photos":
        await add_tag(db, await user_id(client, consented), photo["id"], "cycling", "photo")

    response = await client.delete(f"/me/{kind}/{photo['id']}", headers=auth(consented))

    assert response.status_code == 204
    assert await all_(db, f"SELECT 1 FROM {table}") == []
    assert await all_(db, "SELECT 1 FROM photo_tags") == []
    assert stored_files(tmp_data_dir) == set()
    assert (await client.get(photo["url"], headers=auth(consented))).status_code == 404


async def test_the_last_profile_photo_stays_once_onboarded(
    client, db, consented, tmp_data_dir
):
    """Final review C minor: an onboarded user keeps at least one profile photo (409); while
    onboarding they may still swap their only one."""
    first = (await upload(client, consented, "profile-photos")).raise_for_status().json()
    second = (await upload(client, consented, "profile-photos")).raise_for_status().json()
    me = await user_id(client, consented)
    await db.execute("UPDATE users SET onboarding_step = 'date-card' WHERE id = %s", (me,))

    response = await client.delete(f"/me/profile-photos/{first['id']}", headers=auth(consented))
    assert response.status_code == 204
    response = await client.delete(f"/me/profile-photos/{second['id']}", headers=auth(consented))
    assert response.status_code == 409
    assert await all_(db, "SELECT id FROM profile_photos") == [(second["id"],)]
    assert (await client.get(second["url"], headers=auth(consented))).status_code == 200

    await db.execute("UPDATE users SET onboarding_step = 'share' WHERE id = %s", (me,))
    response = await client.delete(f"/me/profile-photos/{second['id']}", headers=auth(consented))
    assert response.status_code == 204


async def test_photos_are_never_cached(client, consented, tmp_data_dir):
    photo = (await upload(client, consented, "profile-photos")).raise_for_status().json()
    response = await client.get(photo["url"], headers=auth(consented))
    assert response.status_code == 200
    assert response.headers["cache-control"] == "private, no-store"


# Who may see a photo


@pytest.fixture
async def pair(client, db, consented):
    """An owner with a profile and an interest photo, and another user."""
    viewer = await signup(client, "viewer")
    profile = (await upload(client, consented, "profile-photos")).raise_for_status().json()
    interest = (await upload(client, consented, "interest-photos")).raise_for_status().json()

    ids = {
        "owner": await user_id(client, consented),
        "viewer": await user_id(client, viewer),
    }

    class Pair:
        async def sees(self, photo=profile) -> int:
            return (await client.get(photo["url"], headers=auth(viewer))).status_code

        async def sql(self, query: str) -> None:
            await db.execute(query, ids)

    Pair.interest = interest
    return Pair()


def drop_item(status: str, user="viewer", target="owner") -> str:
    expires = (datetime.now(UTC) + timedelta(days=7)).isoformat()
    return (
        "INSERT INTO drop_items (user_id, target_id, status, expires_at) "
        f"VALUES (%({user})s, %({target})s, '{status}', '{expires}')"
    )


def intent(actor: str, target: str, value: str) -> str:
    return (
        "INSERT INTO pair_intents (actor_id, target_id, intent) "
        f"VALUES (%({actor})s, %({target})s, '{value}')"
    )


def match(status: str) -> str:
    # Stored from the owner's side, so the viewer is found as user_b.
    return f"INSERT INTO matches (user_a, user_b, status) VALUES (%(owner)s, %(viewer)s, '{status}')"


async def test_stranger_cannot_see_a_photo(pair):
    assert await pair.sees() == 404


@pytest.mark.parametrize("key", ["0123456789abcdef", "%00", "..%5Csecrets"])
async def test_unknown_or_malformed_key_is_404(client, consented, key):
    response = await client.get(f"/photos/{key}", headers=auth(consented))
    assert response.status_code == 404


@pytest.mark.parametrize(
    ("rows", "expected"),
    [
        ([drop_item("plain")], 200),
        ([drop_item("trailer")], 200),
        ([drop_item("preparing")], 404),
        ([drop_item("expired")], 404),
        ([drop_item("withdrawn")], 404),
        # The item is in the owner's drop, not the viewer's.
        ([drop_item("plain", user="owner", target="viewer")], 404),
        ([match("open")], 200),
        ([match("unmatched")], 404),
        ([match("unmatched"), drop_item("plain")], 404),
        ([intent("owner", "viewer", "interested")], 200),  # "Likes you"
        ([intent("owner", "viewer", "sent_agent")], 200),
        ([intent("owner", "viewer", "passed")], 404),
        ([intent("viewer", "owner", "interested")], 404),
        ([intent("owner", "viewer", "interested"), intent("viewer", "owner", "passed")], 404),
        ([drop_item("plain"), "INSERT INTO blocks VALUES (%(owner)s, %(viewer)s)"], 404),
        ([match("open"), "INSERT INTO blocks VALUES (%(viewer)s, %(owner)s)"], 404),
    ],
)
async def test_photo_visible_only_to_owner_or_related(pair, rows, expected):
    for row in rows:
        await pair.sql(row)
    assert await pair.sees() == expected


async def test_interest_photos_are_for_their_owner_only(pair):
    await pair.sql(match("open"))
    assert await pair.sees() == 200
    assert await pair.sees(pair.interest) == 404
