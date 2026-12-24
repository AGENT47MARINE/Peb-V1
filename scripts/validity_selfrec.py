"""Phase 0b, self-recognition (spec §9): `uv run python scripts/validity_selfrec.py`.

Run it once at least 3 testers have finished onboarding, and hand the laptop to each in turn.
Each sees three anonymised practice transcripts, one from their own agent, and picks theirs.
The result is appended to `docs/eval/phase0-<date>.md`: tester ids and right or wrong only,
never names or transcripts. PASS is above 50%.
"""

import asyncio
import random
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import psycopg
from psycopg.rows import tuple_row

from pebblin_api.routes.dates import visible_turns
from pebblin_core.config import Settings
from pebblin_core.winloop import use_selector_loop

EVAL_DIR = Path(__file__).resolve().parents[1] / "docs" / "eval"
MIN_TESTERS = 3
LETTERS = ("A", "B", "C")
"""A tuple, not a string: `"AB" in "ABC"` holds, `"AB" in ("A", "B", "C")` does not."""

# Every finished practice date seen from each side: the tester's agent (a) and the persona's (b).
_SIDES = """
SELECT d.id, s.side, u.id, u.is_synthetic, d.user_a, u.gender, u.interested_in,
       a.first_name, b.first_name
FROM dates d
JOIN users a ON a.id = d.user_a
JOIN users b ON b.id = d.user_b
CROSS JOIN LATERAL (VALUES ('a', d.user_a), ('b', d.user_b)) s(side, user_id)
JOIN users u ON u.id = s.user_id
WHERE d.kind = 'practice' AND d.status = 'done'
ORDER BY d.id
"""


@dataclass(frozen=True)
class Transcript:
    owner: int
    text: str


@dataclass(frozen=True)
class Trial:
    tester: int
    options: list[Transcript]


@dataclass(frozen=True)
class _Side:
    date_id: int
    side: str
    user_id: int
    synthetic: bool
    practised_by: int
    gender: str
    interested_in: frozenset[str]
    names: tuple[str, ...]


async def _transcript(conn: psycopg.AsyncConnection, side: _Side) -> Transcript:
    """The lines as the app shows them, with names hidden."""
    _, turns = await visible_turns(conn, side.date_id, "a", -1)
    lines = []
    for turn in turns:
        text = turn.text
        for name in side.names:
            text = re.sub(rf"(?<!\w){re.escape(name)}(?!\w)", "[name]", text, flags=re.IGNORECASE)
        lines.append(f"{'This agent' if turn.speaker == side.side else 'Other'}: {text}")
    return Transcript(side.user_id, "\n".join(lines))


async def load_trials(conn: psycopg.AsyncConnection, rng: random.Random) -> list[Trial]:
    """One trial per tester who has practised and for whom two others can be found.

    The two others share the tester's gender and who they are interested in, so that neither
    gives a transcript away. Other testers come first, then personas; never a date the tester
    watched themselves.
    """
    cur = conn.cursor(row_factory=tuple_row)
    await cur.execute(_SIDES)
    latest: dict[int, _Side] = {}  # one transcript per person, their newest
    sides = [
        _Side(d, side, user, synthetic, by, gender, frozenset(wants or ()), (a or "", b or ""))
        for d, side, user, synthetic, by, gender, wants, a, b in await cur.fetchall()
    ]
    for side in sides:
        if side.synthetic or side.side == "a":
            latest[side.user_id] = side

    trials = []
    for own in (s for s in latest.values() if not s.synthetic):
        like = [
            s
            for s in latest.values()
            if s.user_id != own.user_id
            and s.practised_by != own.user_id
            and (s.gender, s.interested_in) == (own.gender, own.interested_in)
        ]
        rng.shuffle(like)
        like.sort(key=lambda s: s.synthetic)
        if len(like) < 2:
            continue
        options = [await _transcript(conn, s) for s in (own, *like[:2])]
        rng.shuffle(options)
        trials.append(Trial(own.user_id, options))
    return trials


def verdict(picks: list[bool]) -> str | None:
    """PASS above half, else FAIL. None with too few testers to say."""
    if len(picks) < MIN_TESTERS:
        return None
    return "PASS" if 2 * sum(picks) > len(picks) else "FAIL"


def report(results: list[tuple[int, bool]], day: date) -> str:
    picks = [right for _, right in results]
    outcome = verdict(picks)
    lines = [
        f"## Self-recognition, {day.isoformat()}",
        "",
        "| Tester id | Picked their own |",
        "|---|---|",
        *(f"| {tester} | {'yes' if right else 'no'} |" for tester, right in results),
        "",
        f"{sum(picks)} of {len(picks)} picked their own. Pass mark: above 50%.",
        "",
    ]
    if outcome is None:
        lines.append(f"**No verdict:** at least {MIN_TESTERS} testers are needed.")
    elif outcome == "PASS":
        lines.append("**PASS**")
    else:
        lines.append("**FAIL: stop feature work: fix intake and correction.**")
    return "\n".join(lines) + "\n"


def _ask(trial: Trial, username: str) -> bool:
    input(f"\nHand the laptop to {username}, then press Enter.")
    for letter, option in zip(LETTERS, trial.options):
        print(f"\n--- {letter} ---\n{option.text}")
    pick = ""
    while pick not in LETTERS:
        pick = input("\nWhich one is your agent? (A, B or C): ").strip().upper()
    print("\033[2J\033[H", end="")  # clear the screen before the next tester
    return trial.options[LETTERS.index(pick)].owner == trial.tester


async def main() -> None:
    async with await psycopg.AsyncConnection.connect(Settings().database_url) as conn:
        trials = await load_trials(conn, random.Random())
        cur = await conn.execute("SELECT id, username FROM users WHERE NOT is_synthetic")
        usernames = dict(await cur.fetchall())
    if not trials:
        print("No tester has a practice date and two others to compare it with yet.")
        return
    skipped = len(usernames) - len(trials)
    if skipped:
        print(f"{skipped} tester(s) left out: no finished practice date, or too few like them.")
    results = [(trial.tester, _ask(trial, usernames[trial.tester])) for trial in trials]

    today = date.today()
    EVAL_DIR.mkdir(parents=True, exist_ok=True)
    path = EVAL_DIR / f"phase0-{today.isoformat()}.md"
    text = report(results, today)
    with path.open("a", encoding="utf-8") as file:
        file.write(("\n" if path.stat().st_size else "") + text)
    print(f"\n{text}\nAppended to {path}")


if __name__ == "__main__":
    from pebblin_core.models import force_offline

    force_offline(Settings().data_dir)  # the CPU models load from disk, never the Hub
    use_selector_loop()
    asyncio.run(main())
