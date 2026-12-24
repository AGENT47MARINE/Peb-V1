"""Fixtures for the Date Drop routes, imported by `conftest.py`."""

import pytest

from access_cases import Owned
from drops_helpers import axis, insert_item, make_person, set_intent


@pytest.fixture
async def drop_tester(db, tester) -> int:
    """The signed-up tester (Tess, seeking men) onboarded, with vectors: someone the picks
    can fill a drop for."""
    await db.execute(
        "UPDATE users SET onboarding_complete = true, max_km = 50, age_min = 20, age_max = 40, "
        "first_name = 'Tess' WHERE id = %s",
        (tester,),
    )
    await db.execute(
        "INSERT INTO user_vectors (user_id, self_vec, seek_vec) VALUES (%s, %s, %s)",
        (tester, axis(0), axis(0)),
    )
    return tester


@pytest.fixture
def man(db, make_users):
    """`await man("Ravi", is_synthetic=True)`: a man of 29 in Mumbai who seeks women."""

    async def make(first_name: str, **columns) -> int:
        return await make_person(make_users, db, first_name, **columns)

    return make


@pytest.fixture
async def owned_drop_item(db, token, drop_tester, man) -> Owned:
    """A plain card in the tester's list."""
    persona = await man("Arun", is_synthetic=True)
    return Owned(token, {"item_id": await insert_item(db, drop_tester, persona)})


@pytest.fixture
async def liker(db, token, drop_tester, man) -> Owned:
    """An AI persona in the tester's "Likes you": interested in her."""
    persona = await man("Kunal", is_synthetic=True)
    await set_intent(db, persona, drop_tester, "interested")
    return Owned(token, {"user_id": persona})
