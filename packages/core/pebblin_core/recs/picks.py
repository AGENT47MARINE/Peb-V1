"""Whom to suggest to a user each day: hard filters in SQL, then a reciprocal re-rank.

A `Pick.score` orders suggestions on the server. It is never sent to a client.
The API may import this module: it never reaches a model.
"""

from dataclasses import dataclass

import numpy as np
from psycopg import AsyncConnection
from psycopg.rows import dict_row

from pebblin_core.geo import distance_band
from pebblin_core.persona import build

SHORTLIST = 300  # the nearest by vector among those who pass the hard filters
MMR_LAMBDA = 0.8  # 1 is score alone; lower spreads similar people further apart
PASS_DAYS = 30
KM_PENALTY = 0.01
LIKED_ME_BONUS = 0.15
TESTER_BONUS = 0.05

# The dealbreaker rule, defined once: (key, two answers that cannot go together, reason).
# Both `dealbreaker_clash` and the hard filter's SQL are made from it.
_CLASHES = (
    ("kids", ("want", "dont_want"), "kids"),
    ("intent", ("long_term", "casual"), "relationship intent"),
)


def _clash_sql(mine: str, theirs: str) -> str:
    """True when two `dealbreakers` jsonb values clash. NULL or false when they do not."""
    return " OR ".join(
        f"({mine}->>'{key}', {theirs}->>'{key}') IN (('{x}', '{y}'), ('{y}', '{x}'))"
        for key, (x, y), _ in _CLASHES
    )


def dealbreaker_clash(a: dict, b: dict) -> str | None:
    """Why two users' dealbreakers rule each other out, or None."""
    for key, (x, y), reason in _CLASHES:
        if (a.get(key), b.get(key)) in ((x, y), (y, x)):
            return reason
    return None


def harmonic(a: float, b: float) -> float:
    """High only when both are: how much two people suit each other, from each side."""
    return 2 * a * b / (a + b) if a > 0 and b > 0 else 0.0


@dataclass(frozen=True)
class Pick:
    user_id: int
    score: float
    distance_band: str
    is_synthetic: bool
    ai_mode: str


def _age(column: str) -> str:
    """Whole years on `%(today)s` (YYYYMMDD), counted as `build.age_on` does."""
    return f"(%(today)s - to_char({column}, 'YYYYMMDD')::int) / 10000"


_DEALBREAKERS = (
    "SELECT value FROM persona_fields "
    "WHERE user_id = {}.id AND path = 'dealbreakers' AND valid_to IS NULL"
)

_CANDIDATES = f"""
WITH me AS (
    SELECT u.*, v.self_vec, v.seek_vec, ({_DEALBREAKERS.format("u")}) AS dealbreakers
    FROM users u LEFT JOIN user_vectors v ON v.user_id = u.id
    WHERE u.id = %(user)s
)
SELECT c.id, c.is_synthetic, c.ai_mode, v.self_vec,
       1 - (v.self_vec <=> me.seek_vec) AS s_ab,
       1 - (v.seek_vec <=> me.self_vec) AS s_ba,
       ST_Distance(me.geo, c.geo) / 1000 AS km,
       EXISTS (SELECT 1 FROM pair_intents i WHERE i.actor_id = c.id AND i.target_id = me.id
               AND i.intent IN ('interested', 'sent_agent')) AS likes_me
FROM me
JOIN users c ON c.id <> me.id
JOIN user_vectors v ON v.user_id = c.id AND v.self_vec IS NOT NULL
WHERE c.onboarding_complete
  AND (c.is_synthetic OR NOT %(synthetic_only)s)
  AND c.id <> ALL(%(exclude)s::bigint[])
  AND c.gender = ANY(me.interested_in)
  AND me.gender = ANY(c.interested_in)
  AND {_age("c.birth_date")} BETWEEN me.age_min AND me.age_max
  AND {_age("me.birth_date")} BETWEEN c.age_min AND c.age_max
  AND ST_DWithin(me.geo, c.geo, least(me.max_km, c.max_km) * 1000)
  AND NOT EXISTS (SELECT 1 FROM blocks b
                  WHERE (b.blocker_id, b.blocked_id) IN ((me.id, c.id), (c.id, me.id)))
  AND NOT EXISTS (SELECT 1 FROM pair_intents i
                  WHERE (i.actor_id, i.target_id) IN ((me.id, c.id), (c.id, me.id))
                  AND i.intent = 'passed'
                  AND i.updated_at > now() - make_interval(days => {PASS_DAYS}))
  AND NOT EXISTS (SELECT 1 FROM matches m
                  WHERE (m.user_a, m.user_b) IN ((me.id, c.id), (c.id, me.id)))
  AND NOT coalesce({_clash_sql("me.dealbreakers", f'({_DEALBREAKERS.format("c")})')}, false)
ORDER BY v.self_vec <=> (SELECT seek_vec FROM me)
LIMIT %(shortlist)s
"""


def _diverse(scored: list[tuple[Pick, np.ndarray]], k: int) -> list[Pick]:
    """Maximal marginal relevance: each choice trades its score against likeness to the chosen."""
    chosen: list[Pick] = []
    left = list(scored)
    likeness = [0.0] * len(left)  # to the closest already chosen
    while left and len(chosen) < k:
        best = max(
            range(len(left)),
            key=lambda i: MMR_LAMBDA * left[i][0].score - (1 - MMR_LAMBDA) * likeness[i],
        )
        pick, vector = left.pop(best)
        del likeness[best]
        chosen.append(pick)
        for i, (_, other) in enumerate(left):
            similarity = float(vector @ other)  # the vectors have unit length
            likeness[i] = similarity if len(chosen) == 1 else max(likeness[i], similarity)
    return chosen


async def compute_picks(
    conn: AsyncConnection, user_id: int, k: int, exclude: set[int], *, synthetic_only: bool = False
) -> list[Pick]:
    """Up to `k` people for `user_id`, best first; only AI personas if `synthetic_only`.
    Needs a connection that knows pgvector."""
    async with conn.transaction():
        # Without it, an HNSW scan stops before enough candidates have passed the filters.
        await conn.execute("SET LOCAL hnsw.iterative_scan = relaxed_order")
        cur = conn.cursor(row_factory=dict_row)
        await cur.execute(
            _CANDIDATES,
            {
                "user": user_id,
                "exclude": list(exclude),
                "synthetic_only": synthetic_only,
                "today": int(build.today().strftime("%Y%m%d")),
                "shortlist": SHORTLIST,
            },
        )
        rows = await cur.fetchall()

    scored = []
    for row in rows:
        score = (
            harmonic(row["s_ab"] or 0.0, row["s_ba"] or 0.0)  # NULL: that side wrote nothing
            - KM_PENALTY * row["km"]
            + LIKED_ME_BONUS * row["likes_me"]
            + TESTER_BONUS * (not row["is_synthetic"])
        )
        pick = Pick(
            row["id"], score, distance_band(row["km"]), row["is_synthetic"], row["ai_mode"]
        )
        scored.append((pick, row["self_vec"].to_numpy()))
    return _diverse(scored, k)
