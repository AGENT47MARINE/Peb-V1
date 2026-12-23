"""Daily picks. The caller seeks along axis 0 and is along axis 1, so a candidate's two
similarities are simply its weights on those axes."""

import itertools
import math
from datetime import date

import pytest
from pgvector import Vector

from helpers import all_
from pebblin_core.config import Settings
from pebblin_core.persona import build
from pebblin_core.persona.store import set_field
from pebblin_core.recs import picks
from pebblin_core.recs.picks import Pick, compute_picks, dealbreaker_clash, harmonic

TODAY = date(2026, 12, 24)
LAT, LON = Settings(_env_file=None).city_center


@pytest.fixture(autouse=True)
def _fixed_day(monkeypatch):
    monkeypatch.setattr(build, "today", lambda: TODAY)


def vec(weights: dict[int, float], spare: int) -> Vector:
    """A unit vector with these weights. The rest of its length goes on the `spare` axis."""
    values = [0.0] * 1024
    for axis, weight in weights.items():
        values[axis] = weight
    values[spare] = math.sqrt(max(0.0, 1 - sum(w * w for w in weights.values())))
    return Vector(values)


def point(km: float) -> str:
    """`km` north of the city centre."""
    return f"SRID=4326;POINT({LON} {LAT + km / 110.7})"


@pytest.fixture
def person(db, make_users):
    """`await person(...)` adds an onboarded user with vectors and returns their id."""
    spares = itertools.count(10, 2)

    async def add(*, s_ab=0.5, s_ba=0.5, km=1.0, self_vec=None, dealbreakers=None, **columns):
        row = {
            "gender": "man",
            "interested_in": ["woman"],
            "birth_date": date(1998, 7, 14),
            "age_min": 18,
            "age_max": 99,
            "max_km": 50,
            "geo": point(km),
            "onboarding_complete": True,
            **columns,
        }
        [user_id] = await make_users(1, **row)
        spare = next(spares)
        await db.execute(
            "INSERT INTO user_vectors (user_id, self_vec, seek_vec) VALUES (%s, %s, %s)",
            (user_id, self_vec or vec({0: s_ab}, spare), vec({1: s_ba}, spare + 1)),
        )
        if dealbreakers:
            await set_field(db, user_id, "dealbreakers", dealbreakers, "user")
        return user_id

    return add


@pytest.fixture
def me(person):
    """`await me(...)` adds the caller: a woman seeking men."""

    async def add(**columns):
        columns = {"gender": "woman", "interested_in": ["man"], "km": 0, **columns}
        return await person(**columns)

    return add


@pytest.fixture
async def uid(db, me) -> int:
    user_id = await me()
    await db.execute(
        "UPDATE user_vectors SET seek_vec = %s, self_vec = %s WHERE user_id = %s",
        (vec({0: 1.0}, 2), vec({1: 1.0}, 3), user_id),
    )
    return user_id


async def ids(db, user_id, k=10, exclude=frozenset()) -> set[int]:
    return {p.user_id for p in await compute_picks(db, user_id, k, set(exclude))}


async def intend(db, actor, target, intent, days_ago=0):
    await db.execute(
        "INSERT INTO pair_intents (actor_id, target_id, intent, updated_at) "
        "VALUES (%s, %s, %s, now() - make_interval(days => %s))",
        (actor, target, intent, days_ago),
    )


def test_harmonic():
    assert harmonic(0.9, 0.1) == pytest.approx(0.18)
    assert harmonic(0.5, 0.5) == pytest.approx(0.5)
    assert harmonic(0.0, 0.9) == harmonic(0.9, 0.0) == harmonic(-0.5, 0.9) == 0


async def test_pick_fields(db, uid, person):
    other = await person(s_ab=0.6, s_ba=0.3, km=3, is_synthetic=True, ai_mode="scout")

    [pick] = await compute_picks(db, uid, 5, set())

    assert pick == Pick(other, pytest.approx(0.4 - 0.03, abs=1e-3), "2–5 km", True, "scout")


async def test_orientation_both_ways(db, uid, person):
    both = await person()
    await person(gender="woman")  # not who I am looking for
    await person(interested_in=["man"])  # not looking for me
    several = await person(gender="man", interested_in=["man", "woman"])

    assert await ids(db, uid) == {both, several}


async def test_ages_within_both_ranges_to_the_day(db, person, me):
    # The caller turns 30 today.
    uid = await me(birth_date=date(1996, 12, 24), age_min=25, age_max=30)
    just_25 = await person(birth_date=date(2001, 12, 24))
    await person(birth_date=date(2001, 12, 25))  # 24 until tomorrow
    still_30 = await person(birth_date=date(1995, 12, 25))
    await person(birth_date=date(1995, 12, 24))  # 31 today
    takes_30 = await person(age_min=30, age_max=30)
    await person(age_min=31)  # I am too young for them
    await person(age_max=29)  # and too old

    assert await ids(db, uid) == {just_25, still_30, takes_30}


@pytest.mark.parametrize(("today", "old_enough"), [("2026-02-28", False), ("2026-03-01", True)])
async def test_leap_day_birthday(db, person, me, monkeypatch, today, old_enough):
    monkeypatch.setattr(build, "today", lambda: date.fromisoformat(today))
    uid = await me(age_min=26)
    leapling = await person(birth_date=date(2000, 2, 29))

    assert (leapling in await ids(db, uid)) is old_enough


async def test_smaller_of_the_two_max_distances(db, person, me):
    uid = await me(max_km=10)
    near = await person(km=8)
    await person(km=12)  # beyond my limit
    await person(km=8, max_km=5)  # beyond theirs

    assert await ids(db, uid) == {near}


async def test_only_onboarded_people_with_vectors_and_never_myself(db, uid, person, make_users):
    other = await person(interested_in=["man", "woman"], gender="man")
    await person(onboarding_complete=False)
    await make_users(
        1, gender="man", interested_in=["woman"], birth_date=date(1998, 7, 14), age_min=18,
        age_max=99, max_km=50, geo=point(1), onboarding_complete=True,
    )  # no vectors yet
    await db.execute("UPDATE users SET interested_in = '{man,woman}' WHERE id = %s", (uid,))

    assert await ids(db, uid) == {other}


async def test_blocked_either_way_excluded(db, uid, person):
    i_blocked, blocked_me, fine = await person(), await person(), await person()
    await db.execute(
        "INSERT INTO blocks (blocker_id, blocked_id) VALUES (%s, %s), (%s, %s)",
        (uid, i_blocked, blocked_me, uid),
    )

    assert await ids(db, uid) == {fine}


async def test_pass_suppressed_30_days(db, uid, person):
    recent, old, liked = await person(), await person(), await person()
    await intend(db, uid, recent, "passed", days_ago=29)
    await intend(db, uid, old, "passed", days_ago=31)
    await intend(db, uid, liked, "interested", days_ago=1)

    assert await ids(db, uid) == {old, liked}


async def test_a_pass_on_me_suppresses_the_pair_too(db, uid, person):
    recent, old = await person(), await person()
    await intend(db, recent, uid, "passed", days_ago=29)
    await intend(db, old, uid, "passed", days_ago=31)

    assert await ids(db, uid) == {old}


async def test_anyone_ever_matched_excluded(db, uid, person):
    open_match, unmatched, fine = await person(), await person(), await person()
    for a, b, status, chat in (
        (open_match, uid, "open", "open"),
        (uid, unmatched, "unmatched", "closed"),
    ):
        [(match_id,)] = await all_(
            db,
            "INSERT INTO matches (user_a, user_b, status) VALUES (%s, %s, %s) RETURNING id",
            (a, b, status),
        )
        await db.execute("INSERT INTO chats (match_id, status) VALUES (%s, %s)", (match_id, chat))

    assert await ids(db, uid) == {fine}


@pytest.mark.parametrize(
    ("key", "values", "clashing", "reason"),
    [
        ("kids", ("want", "dont_want", "open"), {"want", "dont_want"}, "kids"),
        (
            "intent",
            ("long_term", "casual", "figuring_out"),
            {"long_term", "casual"},
            "relationship intent",
        ),
    ],
)
async def test_dealbreaker_clash_excluded_and_python_mirror_agrees(
    db, person, me, key, values, clashing, reason
):
    base = {"kids": "open", "smoking": "no", "intent": "figuring_out"}
    uid = await me()
    others = {value: await person(dealbreakers={**base, key: value}) for value in values}

    for mine in values:
        a = {**base, key: mine}
        await set_field(db, uid, "dealbreakers", a, "user")  # earlier answers must not count
        picked = await ids(db, uid)
        for theirs, other in others.items():
            clash = dealbreaker_clash(a, {**base, key: theirs})
            assert clash == (reason if {mine, theirs} == clashing else None)
            assert (other not in picked) is (clash is not None), (mine, theirs)


def test_no_answers_never_clash():
    assert dealbreaker_clash({}, {"kids": "want", "intent": "casual"}) is None
    assert dealbreaker_clash({}, {}) is None


async def test_off_users_still_recommended(db, uid, person):
    modes = {await person(ai_mode=mode): mode for mode in ("off", "ask", "scout")}

    found = {p.user_id: p.ai_mode for p in await compute_picks(db, uid, 10, set())}

    assert found == modes


async def test_k_and_exclude_respected(db, uid, person):
    best, second, third = [await person(s_ab=s, s_ba=s) for s in (0.9, 0.6, 0.3)]

    assert await ids(db, uid, k=2) <= {best, second, third}
    assert len(await ids(db, uid, k=2)) == 2
    assert await ids(db, uid, exclude={best, third}) == {second}
    assert await compute_picks(db, uid, 0, set()) == []
    assert await compute_picks(db, uid, -1, set()) == []


async def test_score_terms(db, uid, person):
    plain = await person()
    far = await person(km=11)
    likes_me = await person()
    sent_agent = await person()
    passed_me_over = await person()
    synthetic = await person(is_synthetic=True)
    one_sided = await person(s_ab=0.9, s_ba=0.0)
    await intend(db, likes_me, uid, "interested")
    await intend(db, sent_agent, uid, "sent_agent")
    await intend(db, passed_me_over, uid, "passed", days_ago=40)

    score = {p.user_id: p.score for p in await compute_picks(db, uid, 10, set())}

    assert score[plain] == pytest.approx(0.5 - 0.01 + 0.05, abs=1e-3)
    assert score[plain] - score[far] == pytest.approx(0.10, abs=1e-3)
    assert score[likes_me] - score[plain] == pytest.approx(0.15, abs=1e-3)
    assert score[sent_agent] == pytest.approx(score[likes_me], abs=1e-3)
    assert score[passed_me_over] == pytest.approx(score[plain], abs=1e-3)
    assert score[plain] - score[synthetic] == pytest.approx(0.05, abs=1e-3)
    assert score[one_sided] == pytest.approx(-0.01 + 0.05, abs=1e-3)


async def test_near_duplicates_are_spread_out(db, uid, person):
    twin_self = vec({0: 0.8}, 500)
    best = await person(self_vec=twin_self, s_ba=0.8)
    twin = await person(self_vec=twin_self, s_ba=0.75)
    different = await person(s_ab=0.7, s_ba=0.7)

    chosen = await compute_picks(db, uid, 3, set())

    assert [p.user_id for p in chosen] == [best, different, twin]
    assert chosen[1].score < chosen[2].score  # moved up despite scoring less


async def test_filters_apply_before_the_shortlist_is_cut(db, uid, person, monkeypatch):
    monkeypatch.setattr(picks, "SHORTLIST", 1)
    await person(s_ab=0.99, onboarding_complete=False)
    closest = await person(s_ab=0.8, s_ba=0.1)
    await person(s_ab=0.7, s_ba=0.9)  # scores higher, but is not on the shortlist

    assert await ids(db, uid) == {closest}


async def test_iterative_scan_is_set_for_the_transaction(db, uid):
    async with db.transaction():
        await compute_picks(db, uid, 5, set())
        assert await all_(db, "SHOW hnsw.iterative_scan") == [("relaxed_order",)]
    assert await all_(db, "SHOW hnsw.iterative_scan") == [("off",)]
