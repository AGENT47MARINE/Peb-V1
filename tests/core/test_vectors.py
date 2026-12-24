import math
from datetime import date

import pytest

from helpers import all_
from pebblin_core.guards.pii import PiiSpan
from pebblin_core.jobs import Priority, enqueue
from pebblin_core.persona.store import add_never_share, set_field
from pebblin_core.persona.vectors import BgeM3Embedder, nudge, refresh_user_vectors


class StubEmbedder:
    """The first text becomes the first unit vector, the second the second."""

    def __init__(self) -> None:
        self.texts: list[str] = []

    def embed(self, texts):
        self.texts += texts
        return [[float(i == j) for i in range(1024)] for j in range(len(texts))]


@pytest.fixture
async def uid(db, make_users) -> int:
    [user_id] = await make_users(1, first_name="Asha", birth_date=date(1998, 7, 14))
    await add_never_share(db, user_id, [PiiSpan("Infosys", "org", 0, 7, True)])
    values = {
        "prompts": [
            {"prompt_id": "perfect_sunday", "answer": "A slow breakfast"},
            {"prompt_id": "argue_about", "answer": "Infosys canteen is great"},
            {"prompt_id": "looking_for", "answer": "laughs easily"},
        ],
        "quickfire": [{"pair_id": "plan_or_wing", "choice": "left"}],
        "pet_peeves": ["late"],
        "dealbreakers": {"kids": "open", "smoking": "no", "intent": "long_term"},
    }
    for path, value in values.items():
        await set_field(db, user_id, path, value, "user")
    await db.execute(
        "INSERT INTO photo_tags (user_id, tag_id, status, source) "
        "VALUES (%s, 'cycling', 'accepted', 'manual'), (%s, 'hiking', 'rejected', 'manual')",
        (user_id, user_id),
    )
    await db.execute(
        "INSERT INTO date_cards (user_id, version, card, hash) "
        "VALUES (%s, 1, '{\"style_summary\": \"Dry and curious.\"}', 'h')",
        (user_id,),
    )
    return user_id


async def vectors(db) -> list[tuple]:
    return await all_(db, "SELECT self_vec, seek_vec FROM user_vectors")


async def test_vectors_are_built_from_the_right_text(db, uid):
    embedder = StubEmbedder()

    await refresh_user_vectors(db, uid, embedder)
    await refresh_user_vectors(db, uid, embedder)  # replaces the row

    self_text, seek_text = embedder.texts[:2]
    assert self_text == (
        "My perfect Sunday: A slow breakfast\n"
        "Interests: Cycling\n"
        "prefers plan it over wing it\n"
        "Pet peeve: Being late without saying so\n"
        "Dry and curious."
    )
    assert seek_text == (
        "I'm looking for someone who: laughs easily\nWants a long-term relationship"
    )
    [(self_vec, seek_vec)] = await vectors(db)
    self_vec, seek_vec = self_vec.to_list(), seek_vec.to_list()
    assert len(self_vec) == len(seek_vec) == 1024
    assert (self_vec[0], seek_vec[1]) == (1, 1)


async def test_stored_summary_that_names_a_secret_is_not_embedded(db, uid):
    await db.execute("""UPDATE date_cards SET card = '{"style_summary": "Loves Infosys."}'""")
    embedder = StubEmbedder()

    await refresh_user_vectors(db, uid, embedder)

    assert "Infosys" not in str(embedder.texts)
    assert embedder.texts[0].endswith("Pet peeve: Being late without saying so")


async def test_stored_summary_may_say_the_owners_first_name(db, uid):
    """C1: the owner's first name, a word of their never-share full name, is no leak."""
    await add_never_share(db, uid, [PiiSpan("Asha Zorvathi", "person", 0, 13, True)])
    await db.execute("""UPDATE date_cards SET card = '{"style_summary": "Asha is dry."}'""")
    embedder = StubEmbedder()

    await refresh_user_vectors(db, uid, embedder)

    assert embedder.texts[0].endswith("Asha is dry.")


async def test_worker_refreshes_vectors_from_the_job(pool, db, uid, settings):
    from pebblin_worker.handlers import Deps
    from pebblin_worker.main import run_once

    await enqueue(db, "vectors.refresh", {"user_id": uid}, Priority.VECTORS_REFRESH)

    assert await run_once(pool, Deps(settings, embedder=StubEmbedder()), "test")

    assert await all_(db, "SELECT status FROM jobs") == [("done",)]
    assert len(await vectors(db)) == 1


def cosine(a, b) -> float:
    return sum(x * y for x, y in zip(a, b)) / math.hypot(*a) / math.hypot(*b)


def test_nudge_moves_closer():
    seek, liked = [1.0, 0.0], [0.0, 1.0]

    moved = nudge(seek, liked)

    assert cosine(seek, liked) < cosine(moved, liked) < 1
    assert math.hypot(*moved) == pytest.approx(1)
    assert moved == pytest.approx([0.9 / math.hypot(0.9, 0.1), 0.1 / math.hypot(0.9, 0.1)])
    assert cosine(nudge(seek, liked, alpha=0.5), liked) > cosine(moved, liked)


@pytest.mark.models
def test_bge_m3_on_the_cpu():
    embedder = BgeM3Embedder()

    chai, tea, tax = embedder.embed(
        ["I love a slow cup of chai", "Tea in the morning is my thing", "Filing income tax returns"]
    )

    assert len(chai) == 1024 and math.hypot(*chai) == pytest.approx(1, abs=1e-5)
    assert cosine(chai, tea) > cosine(chai, tax)
    assert {p.device.type for p in embedder._model.parameters()} == {"cpu"}
