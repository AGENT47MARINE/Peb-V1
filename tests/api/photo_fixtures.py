"""Fixtures for the photo routes, imported by `conftest.py`. No real model is loaded."""

import io

import pytest
from PIL import Image

from access_cases import Owned
from helpers import all_


def picture(color=(20, 140, 90)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (32, 24), color).save(out, "JPEG")
    return out.getvalue()


def upload(client, token: str, kind: str, data: bytes | None = None):
    """POST a photo to `/me/{kind}`."""
    return client.post(
        f"/me/{kind}",
        files={"file": ("p.jpg", picture() if data is None else data, "image/jpeg")},
        headers={"Authorization": f"Bearer {token}"},
    )


class FakeNsfw:
    def __init__(self) -> None:
        self.flagged = False
        self.seen: list[bytes] = []

    def is_nsfw(self, img: bytes) -> bool:
        self.seen.append(img)
        return self.flagged


@pytest.fixture
def tmp_data_dir(app, tmp_path):
    """Photo files go here, not into the real data_dir."""
    app.state.settings = app.state.settings.model_copy(update={"data_dir": tmp_path})
    return tmp_path


@pytest.fixture
def nsfw_fake(app) -> FakeNsfw:
    app.state.nsfw = FakeNsfw()
    return app.state.nsfw


async def set_consents(client, token: str, photo_analysis: bool) -> None:
    body = {"photo_analysis": photo_analysis, "ai_mode": "scout", "watch_together": False}
    response = await client.put(
        "/me/consents", json=body, headers={"Authorization": f"Bearer {token}"}
    )
    response.raise_for_status()


async def _owned_photo(client, token: str, kind: str) -> Owned:
    await set_consents(client, token, True)
    photo = (await upload(client, token, kind)).raise_for_status().json()
    return Owned(token, {"photo_id": photo["id"], "key": photo["url"].rsplit("/", 1)[-1]})


@pytest.fixture
async def owned_profile_photo(client, token, tmp_data_dir, nsfw_fake):
    return await _owned_photo(client, token, "profile-photos")


@pytest.fixture
async def owned_interest_photo(client, token, tmp_data_dir, nsfw_fake):
    return await _owned_photo(client, token, "interest-photos")


@pytest.fixture
async def owned_tag(client, db, token):
    await set_consents(client, token, True)
    [(row_id,)] = await all_(
        db,
        "INSERT INTO photo_tags (user_id, tag_id, status, source) "
        "SELECT id, 'cycling', 'suggested', 'photo' FROM users RETURNING id",
    )
    return Owned(token, {"photo_tag_id": row_id})
