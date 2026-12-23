"""Fixtures for the practice date, imported by `conftest.py`."""

from datetime import date

import pytest

from access_cases import Owned
from date_fixtures import user_id_of
from pebblin_core.persona.store import set_field


@pytest.fixture
async def owned_style_note(db, token) -> Owned:
    """The tester has one style note."""
    uid = await user_id_of(db, "tester")
    await set_field(db, uid, "style_notes", ["Keep it short"], "corrections")
    return Owned(token, {"i": 0})


@pytest.fixture
async def tester(db, token, tester_id) -> int:
    """The signed-up user after basics and location, in Mumbai, with AI dates on."""
    await db.execute(
        "UPDATE users SET first_name = 'Tess', birth_date = %s, gender = 'woman', "
        "interested_in = '{man}', age_min = 25, age_max = 32, ai_mode = 'scout', "
        "geo = ST_SetSRID(ST_MakePoint(72.8777, 19.0760), 4326)::geography WHERE id = %s",
        (date(1997, 3, 2), tester_id),
    )
    return tester_id


@pytest.fixture
def make_persona(make_users):
    """`await make_persona(km=1)`: a synthetic man of 28, `km` north of the tester."""

    async def make(km: float = 1, **columns) -> int:
        row = {
            "is_synthetic": True,
            "gender": "man",
            "birth_date": date.today().replace(year=date.today().year - 28, day=1),
            "geo": f"SRID=4326;POINT(72.8777 {19.0760 + km / 111})",
        }
        [uid] = await make_users(1, **(row | columns))
        return uid

    return make
