"""Versioned persona fields, the never-share list and the banks of fixed answers.

Current paths and their values:
- `prompts`: `[{"prompt_id", "answer"}]`
- `quickfire`: `[{"pair_id", "choice": "left"|"right"}]`
- `pet_peeves`: `[id]`
- `hot_takes`: `[text]`
- `dealbreakers`: `{"kids", "smoking", "intent"}`
- `topics`: `{"work"|"family"|"past_relationships": {"on", "line"}}`, including topics switched off
- `style_notes`: `[text]`, at most 5; `style_notes_upto`: the last correction they cover
"""

import re
import unicodedata
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

import yaml
from psycopg import AsyncConnection
from psycopg.rows import tuple_row
from psycopg.types.json import Jsonb

from pebblin_core.guards.common_words import is_common, is_hinglish
from pebblin_core.guards.pii import PiiSpan, phone_digits

_DATA_DIR = Path(__file__).resolve().parents[4] / "data"


async def set_field(conn: AsyncConnection, user_id: int, path: str, value: Any, source: str) -> None:
    """Make `value` the current one. Earlier values are kept, closed by `valid_to`."""
    async with conn.transaction():
        # Parallel saves take turns, so only one value is ever current.
        await conn.execute("SELECT 1 FROM users WHERE id = %s FOR NO KEY UPDATE", (user_id,))
        # clock_timestamp(): a save that waited for the lock must not predate the one before it.
        cur = conn.cursor(row_factory=tuple_row)
        await cur.execute("SELECT clock_timestamp()")
        (now,) = await cur.fetchone()
        await conn.execute(
            "UPDATE persona_fields SET valid_to = %s "
            "WHERE user_id = %s AND path = %s AND valid_to IS NULL",
            (now, user_id, path),
        )
        await conn.execute(
            "INSERT INTO persona_fields (user_id, path, value, source, valid_from) "
            "VALUES (%s, %s, %s, %s, %s)",
            (user_id, path, Jsonb(value), source, now),
        )


async def current_fields(conn: AsyncConnection, user_id: int) -> dict[str, Any]:
    cur = conn.cursor(row_factory=tuple_row)
    await cur.execute(
        "SELECT path, value FROM persona_fields WHERE user_id = %s AND valid_to IS NULL",
        (user_id,),
    )
    return dict(await cur.fetchall())


_NAME_KINDS = frozenset({"person", "org"})


def _worth_listing(span: PiiSpan) -> bool:
    """False for a span that would withhold ordinary talk if it were listed (C4, D1): one
    common word ("love" of a misread "Insta: love it", "@love" too), one with no letters,
    one under 3 characters, a contact of letters only and 3 letters or fewer ("Men" of
    "X-Men"), or one Hinglish word ("kuch" of "insta: kuch bhi"). A phone number has no
    letters by nature and is listed; so is a span with a digit, "_" or "." ("asha_k99",
    "k99"), and a short name or employer ("Rao", "TCS")."""
    text = span.text.strip()
    if len(text) < 3:
        return False
    if not any(c.isalpha() for c in text):
        return span.kind == "phone"
    if text.isalpha() and len(text) <= 3 and span.kind not in _NAME_KINDS:
        return False
    words = re.findall(r"[^\W_]+|_", text)
    return not (len(words) == 1 and (is_common(words[0]) or is_hinglish(words[0])))


def _name(text: str) -> str:
    """`text` for comparing names: any case, any spacing, accents in either form."""
    return unicodedata.normalize("NFC", " ".join(text.split()).casefold())


async def add_never_share(conn: AsyncConnection, user_id: int, spans: list[PiiSpan]) -> None:
    """Add the values not already listed. They are for the output checker only, and never logged.

    The user's own stored first name is left out, so that their agent can say it, also where
    the models read it as an organisation (A5). So is a span `_worth_listing` refuses.
    Either way the span stays cut from what was typed. A phone number in words is listed as
    its digits, so that "saat" and "three" can still be said (C5).
    """
    async with conn.transaction():
        cur = conn.cursor(row_factory=tuple_row)
        await cur.execute(
            "SELECT first_name FROM users WHERE id = %s FOR NO KEY UPDATE", (user_id,)
        )
        (first_name,) = await cur.fetchone()
        own = _name(first_name) if first_name else None
        for span in spans:
            if span.kind in _NAME_KINDS and _name(span.text) == own:
                continue
            if not _worth_listing(span):
                continue
            value = phone_digits(span.text) if span.kind == "phone" else span.text
            await conn.execute(
                "INSERT INTO never_share (user_id, value, kind) SELECT %(user)s, %(value)s, %(kind)s "
                "WHERE NOT EXISTS (SELECT 1 FROM never_share "
                "WHERE user_id = %(user)s AND value = %(value)s)",
                {"user": user_id, "value": value, "kind": span.kind},
            )


async def unlist_first_name(conn: AsyncConnection, user_id: int, first_name: str) -> None:
    """Take a name listed earlier off the list, now that it is the user's first name (A5).
    A value of several words ("Asha Kulkarni") stays, whatever the first name: it holds
    more than a first name."""
    own = _name(first_name)
    if " " in own:
        return
    cur = conn.cursor(row_factory=tuple_row)
    await cur.execute(
        "SELECT id, value FROM never_share WHERE user_id = %s AND kind = ANY(%s)",
        (user_id, list(_NAME_KINDS)),
    )
    same = [row_id for row_id, value in await cur.fetchall() if _name(value) == own]
    await conn.execute("DELETE FROM never_share WHERE id = ANY(%s)", (same,))


async def never_share_for(conn: AsyncConnection, user_id: int) -> list[str]:
    cur = conn.cursor(row_factory=tuple_row)
    await cur.execute("SELECT value FROM never_share WHERE user_id = %s ORDER BY id", (user_id,))
    return [value for (value,) in await cur.fetchall()]


async def never_share_and_names(
    conn: AsyncConnection, user_ids: list[int]
) -> tuple[list[str], list[str]]:
    """Every never-share value of `user_ids` as they are now, and their first names, which
    either side may say (A31c): what stored text is checked against again when it is read
    (item 9, C9)."""
    cur = conn.cursor(row_factory=tuple_row)
    await cur.execute(
        "SELECT u.first_name, ARRAY(SELECT n.value FROM never_share n "
        "WHERE n.user_id = u.id ORDER BY n.id) FROM users u WHERE u.id = ANY(%s) ORDER BY u.id",
        (list(user_ids),),
    )
    rows = await cur.fetchall()
    return [value for _, values in rows for value in values], [name for name, _ in rows if name]


@dataclass(frozen=True)
class Choice:
    """A prompt or a pet peeve."""

    id: str
    text: str


@dataclass(frozen=True)
class Pair:
    id: str
    left: str
    right: str


def _bank(name: str, kind: type) -> dict:
    entries = yaml.safe_load((_DATA_DIR / f"{name}.yaml").read_text(encoding="utf-8"))
    return {entry["id"]: kind(**entry) for entry in entries}


@cache
def load_prompts() -> dict[str, Choice]:
    """`data/prompts.yaml` by id, in file order. The other two banks likewise."""
    return _bank("prompts", Choice)


@cache
def load_quickfire() -> dict[str, Pair]:
    return _bank("quickfire", Pair)


@cache
def load_pet_peeves() -> dict[str, Choice]:
    return _bank("pet_peeves", Choice)
