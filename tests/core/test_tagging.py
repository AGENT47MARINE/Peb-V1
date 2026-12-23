import io
import json

import numpy as np
import pytest
from PIL import Image
from pydantic import ValidationError

from helpers import all_
from pebblin_core.jobs import Job, Priority, enqueue
from pebblin_core.llm.fake import FakeLLM
from pebblin_core.llm.types import Role
from pebblin_core.photos.tagging import (
    PhotoTagger,
    SiglipShortlister,
    TagResult,
    build_tag_schema,
)
from pebblin_core.taxonomy import load_taxonomy
from pebblin_worker.handlers import HANDLERS, CpuModels, Deps, requeue_pending_photos
from pebblin_worker.main import run_once

SHORTLIST = ["cycling", "hiking", "chess", "baking", "gardening", "camping"]


def picture() -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (32, 24), (20, 140, 90)).save(out, "WEBP")
    return out.getvalue()


class Nsfw:
    def __init__(self, flagged: bool = False) -> None:
        self.flagged = flagged

    def is_nsfw(self, img: bytes) -> bool:
        return self.flagged


class Shortlister:
    def __init__(self, person: bool = False) -> None:
        self.person = person

    def is_person(self, img: bytes) -> bool:
        return self.person

    def shortlist(self, img: bytes, k: int = 25) -> list[str]:
        return SHORTLIST[:k]


def reply(tag_ids: list[str], caption: str) -> str:
    """The VLM's raw answer; `FakeLLM` checks it against the schema it is given."""
    return json.dumps({"tag_ids": tag_ids, "caption": caption})


def test_schema_only_allows_shortlist():
    schema = build_tag_schema(["cycling", "hiking"])
    assert schema(tag_ids=["hiking"], caption="A trail").tag_ids == ["hiking"]
    with pytest.raises(ValidationError):
        schema(tag_ids=["chess"], caption="A board")
    with pytest.raises(ValidationError):
        schema(tag_ids=["hiking"] * 6, caption="A trail")
    with pytest.raises(ValidationError):
        schema(tag_ids=[], caption="x" * 121)
    # The model is held to the same list, not only checked afterwards.
    assert schema.model_json_schema()["properties"]["tag_ids"]["items"]["enum"] == [
        "cycling",
        "hiking",
    ]


async def test_tagger_asks_the_vlm_with_the_image_and_shortlist():
    llm = FakeLLM([reply(["cycling", "cycling", "hiking"], "A bicycle on a hill path")])
    img = picture()

    result = await PhotoTagger(Nsfw(), Shortlister(), llm).tag(img)

    assert result == TagResult("tagged", ["cycling", "hiking"], "A bicycle on a hill path")
    [call] = llm.calls
    assert (call.role, call.images) == (Role.VLM, [img])
    assert all(tag in call.messages[-1]["content"] for tag in SHORTLIST)


async def test_sensitive_caption_dropped_tags_kept():
    llm = FakeLLM([reply(["cycling"], "A bicycle outside a temple")])

    result = await PhotoTagger(Nsfw(), Shortlister(), llm).tag(picture())

    assert result == TagResult("tagged", ["cycling"], None)


@pytest.mark.parametrize(
    ("nsfw", "person", "status"),
    [(True, False, "rejected_nsfw"), (False, True, "rejected_person")],
)
async def test_person_and_nsfw_rejected_without_llm_call(nsfw, person, status):
    llm = FakeLLM([])

    result = await PhotoTagger(Nsfw(nsfw), Shortlister(person), llm).tag(picture())

    assert result == TagResult(status, [], None)
    assert llm.calls == []


def test_label_embeddings_are_cached_until_the_labels_change(tmp_path, monkeypatch):
    embedded = []

    def embed(self, texts):
        embedded.append(len(texts))
        return np.ones((len(texts), 4), dtype="f4")

    monkeypatch.setattr(SiglipShortlister, "_embed_texts", embed)
    count = len(load_taxonomy())

    for _ in range(2):  # a second worker reads the file instead
        assert SiglipShortlister(data_dir=tmp_path)._label_embeddings().shape == (count, 4)
    assert embedded == [count]

    cache = tmp_path / "models" / "siglip_labels.npy"
    np.save(cache, np.load(cache)[:-1])  # as if a tag had been added since
    assert SiglipShortlister(data_dir=tmp_path)._label_embeddings().shape == (count, 4)
    assert embedded == [count, count]


# The photo.tag job


@pytest.fixture
async def photo(db, make_users, tmp_path):
    """(user_id, photo_id) of a pending interest photo whose owner allows analysis."""
    [user_id] = await make_users(consents='{"photo_analysis": true}')
    return user_id, await add_photo(db, user_id, tmp_path / "a.webp")


async def add_photo(db, user_id: int, path, status: str = "pending") -> int:
    path.write_bytes(picture())
    [(photo_id,)] = await all_(
        db,
        "INSERT INTO interest_photos (user_id, path, status) VALUES (%s, %s, %s) RETURNING id",
        (user_id, str(path), status),
    )
    return photo_id


async def run_job(db, settings, photo_id: int, llm, shortlister=None) -> None:
    deps = Deps(settings, llm=llm, cpu_models=CpuModels(Nsfw(), shortlister or Shortlister()))
    job = Job(1, "photo.tag", {"photo_id": photo_id}, 20, 1)
    await HANDLERS["photo.tag"](db, job, deps)


async def tags(db) -> list[tuple]:
    return await all_(
        db, "SELECT user_id, photo_id, tag_id, status, source FROM photo_tags ORDER BY id"
    )


async def activity(db) -> list[tuple]:
    return await all_(db, "SELECT user_id, kind, payload FROM activity")


async def test_job_stores_suggestions_and_says_so(db, settings, photo):
    user_id, photo_id = photo

    await run_job(db, settings, photo_id, FakeLLM([reply(["cycling", "chess"], "A bicycle")]))

    assert await all_(db, "SELECT status, caption FROM interest_photos") == [("tagged", "A bicycle")]
    assert await tags(db) == [
        (user_id, photo_id, "cycling", "suggested", "photo"),
        (user_id, photo_id, "chess", "suggested", "photo"),
    ]
    assert await activity(db) == [(user_id, "tags_ready", {"photo_id": photo_id})]


async def test_job_keeps_the_users_earlier_verdict_on_a_tag(db, settings, photo):
    user_id, photo_id = photo
    await db.execute(
        "INSERT INTO photo_tags (user_id, tag_id, status, source) "
        "VALUES (%s, 'cycling', 'rejected', 'manual')",
        (user_id,),
    )

    await run_job(db, settings, photo_id, FakeLLM([reply(["cycling"], "A bicycle")]))

    assert (await tags(db))[-1] == (user_id, photo_id, "cycling", "rejected", "photo")


async def test_job_records_a_rejected_photo_without_tags(db, settings, photo):
    _, photo_id = photo

    await run_job(db, settings, photo_id, FakeLLM([]), Shortlister(person=True))

    assert await all_(db, "SELECT status, caption FROM interest_photos") == [
        ("rejected_person", None)
    ]
    assert await tags(db) == []
    assert await activity(db) == []


@pytest.mark.parametrize(
    "change",
    [
        "DELETE FROM interest_photos",
        """UPDATE users SET consents = '{"photo_analysis": false}'""",
        "UPDATE interest_photos SET status = 'tagged'",
    ],
    ids=["photo deleted", "consent withdrawn", "already tagged"],
)
async def test_job_does_nothing_for_a_photo_not_to_be_tagged(db, settings, photo, change):
    await db.execute(change)

    await run_job(db, settings, photo[1], FakeLLM([]))

    assert await tags(db) == []
    assert await activity(db) == []


@pytest.mark.parametrize(
    "change",
    ["DELETE FROM interest_photos", """UPDATE users SET consents = '{"photo_analysis": false}'"""],
    ids=["photo deleted", "consent withdrawn"],
)
async def test_job_tags_nothing_if_things_change_while_the_model_runs(db, settings, photo, change):
    class ChangesMidway(FakeLLM):
        async def generate_json(self, *args, **kwargs):
            await db.execute(change)
            return await super().generate_json(*args, **kwargs)

    await run_job(db, settings, photo[1], ChangesMidway([reply(["cycling"], "A bicycle")]))

    assert await tags(db) == []
    assert await activity(db) == []
    assert await all_(db, "SELECT 1 FROM interest_photos WHERE status <> 'pending'") == []


async def test_job_does_nothing_if_the_file_is_already_gone(db, settings, photo, tmp_path):
    (tmp_path / "a.webp").unlink()

    await run_job(db, settings, photo[1], FakeLLM([]))

    assert await all_(db, "SELECT status FROM interest_photos") == [("pending",)]


async def test_pending_photos_are_queued_again_at_startup(db, make_users, tmp_path):
    [allowed] = await make_users(consents='{"photo_analysis": true}')
    [refused] = await make_users(consents='{"photo_analysis": false}')
    pending = await add_photo(db, allowed, tmp_path / "a.webp")
    await add_photo(db, allowed, tmp_path / "b.webp", status="tagged")
    await add_photo(db, refused, tmp_path / "c.webp")
    # Its first job failed for want of a handler.
    await db.execute(
        "INSERT INTO jobs (kind, priority, status, dedupe_key) "
        "VALUES ('photo.tag', 20, 'dead', %s)",
        (f"tag:{pending}",),
    )

    await requeue_pending_photos(db)
    await requeue_pending_photos(db)  # the dedupe key stops a second job

    assert await all_(
        db, "SELECT kind, payload, priority, dedupe_key FROM jobs WHERE status = 'queued'"
    ) == [("photo.tag", {"photo_id": pending}, 20, f"tag:{pending}")]


async def test_the_worker_runs_the_job_and_commits_it(db, pool, settings, photo):
    """Through the real loop, on a connection that is not in autocommit."""
    _, photo_id = photo
    deps = Deps(
        settings,
        llm=FakeLLM([reply(["cycling"], "A bicycle")]),
        cpu_models=CpuModels(Nsfw(), Shortlister()),
    )
    await enqueue(db, "photo.tag", {"photo_id": photo_id}, Priority.PHOTO)

    assert await run_once(pool, deps, "test")

    assert await all_(db, "SELECT status, last_error FROM jobs") == [("done", None)]
    assert await all_(db, "SELECT status FROM interest_photos") == [("tagged",)]
    assert [tag[2] for tag in await tags(db)] == ["cycling"]
