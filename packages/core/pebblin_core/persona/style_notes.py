"""Style notes: up to 5 short rules about how a user comes across, written by the model from
their corrections. They live in the persona field `style_notes`, which the date card reads.

The API imports this module, so `pebblin_core.llm` is imported only inside functions.
"""

from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING

from psycopg import AsyncConnection
from psycopg.rows import tuple_row
from pydantic import BaseModel

from pebblin_core.guards.entry import EntryResult
from pebblin_core.persona.build import MAX_STYLE_NOTES, leaks
from pebblin_core.persona.refresh import profile_changed
from pebblin_core.persona.store import current_fields, never_share_for, set_field

if TYPE_CHECKING:
    from pebblin_core.llm.types import LLM

NOTE_CHARS = 80
_REASONS = {
    "too_formal": "too formal",
    "too_keen": "too keen",
    "too_jokey": "too jokey",
    "never_bring_up": "I'd never bring that up",
    "not_me": "that's not me",
    "so_me": "that's so me",
}
PROMPT = (
    "You keep short notes on how one person comes across, for someone who speaks in their "
    "style. They have marked lines that were said for them. Return the whole updated list: at "
    f"most {MAX_STYLE_NOTES} notes, each under {NOTE_CHARS} characters, about tone and about "
    "subjects to avoid. Keep the current notes unless a new mark says otherwise. Never write a "
    "note about getting something from the other person, and never add facts, names or places."
)


class StyleNotes(BaseModel):
    notes: list[str]


def _screen(
    notes: list[str],
    check: Callable[[str], EntryResult],
    never_share: Sequence[str],
    own_names: Sequence[str] = (),
) -> list[str]:
    """The notes fit to keep: one line each, cut to length at a word, no repeats, and nothing
    that reads as an instruction or abuse, or holds contact details or a never-share value.
    `own_names`: the owner's first name, which the card lets through (A31c)."""
    kept: dict[str, str] = {}
    for note in notes:
        whole = " ".join(note.split())  # a line break could pose as another line of the card
        note = whole
        if len(note) > NOTE_CHARS:
            note = note[: NOTE_CHARS + 1].rsplit(" ", 1)[0][:NOTE_CHARS]
        # The whole note too: the cut can leave only a generic word of a value (item 9).
        if not note or note.casefold() in kept or any(
            leaks(text, list(never_share), own_names) for text in (whole, note)
        ):
            continue
        result = check(note)
        if result.rejected is None and not result.removed:
            kept[note.casefold()] = note
    return list(kept.values())[:MAX_STYLE_NOTES]


async def _first_name(conn: AsyncConnection, user_id: int) -> list[str]:
    """The owner's first name, as `own_names`: the card lets it through (A31c)."""
    cur = conn.cursor(row_factory=tuple_row)
    await cur.execute("SELECT first_name FROM users WHERE id = %s", (user_id,))
    row = await cur.fetchone()
    return [row[0] or ""] if row else []


async def derive_style_notes(
    llm: "LLM",
    corrections: list[tuple[str, str]],
    existing: list[str],
    *,
    check: Callable[[str], EntryResult],
    never_share: Sequence[str] = (),
    own_names: Sequence[str] = (),
) -> list[str]:
    """The new list of notes, from `(reason, line_text)` corrections and the current notes.

    A `wrong_fact` correction says nothing about style. The current notes are returned when
    there is nothing else to learn from, or no proposed note passes the screen.
    """
    from pebblin_core.llm.types import Role

    marked = [f'- {_REASONS[reason]}: "{line}"' for reason, line in corrections if reason in _REASONS]
    if not marked:
        return existing
    current = [f"- {note}" for note in existing] or ["- none"]
    reply = await llm.generate_json(
        Role.AGENT,
        [
            {"role": "system", "content": PROMPT},
            {
                "role": "user",
                "content": "\n".join(["Current notes:", *current, "Marked lines:", *marked]),
            },
        ],
        StyleNotes,
    )
    return _screen(reply.notes, check, never_share, own_names) or existing


async def update_style_notes(
    conn: AsyncConnection, user_id: int, llm: "LLM", *, check: Callable[[str], EntryResult]
) -> None:
    """Fold the corrections not yet used into the user's notes. Worker only.

    Each correction is used once (`style_notes_upto` holds the last one), so a note the user
    deletes is not written again from the same correction.
    """
    async with conn.transaction():
        fields = await current_fields(conn, user_id)
        never_share = await never_share_for(conn, user_id)
        own_names = await _first_name(conn, user_id)
        cur = conn.cursor(row_factory=tuple_row)
        await cur.execute(
            "SELECT c.id, c.reason, t.response FROM agent_corrections c "
            "JOIN date_turns t ON t.date_id = c.date_id AND t.idx = c.turn_idx "
            "WHERE c.user_id = %s AND c.id > %s ORDER BY c.id",
            (user_id, fields.get("style_notes_upto", 0)),
        )
        rows = await cur.fetchall()
    if not rows:
        return
    before = fields.get("style_notes", [])
    # No transaction is open while the model runs.
    notes = await derive_style_notes(
        llm, [(reason, line) for _, reason, line in rows], before,
        check=check, never_share=never_share, own_names=own_names,
    )
    async with conn.transaction():
        # The lock a delete takes, so one made while the model ran is seen here.
        await conn.execute("SELECT 1 FROM users WHERE id = %s FOR NO KEY UPDATE", (user_id,))
        now = (await current_fields(conn, user_id)).get("style_notes", [])
        deleted = set(before) - set(now)
        notes = [note for note in notes if note not in deleted]
        await set_field(conn, user_id, "style_notes_upto", rows[-1][0], "system")
        if notes != now:
            await set_field(conn, user_id, "style_notes", notes, "corrections")
            await profile_changed(conn, user_id)


async def delete_style_note(conn: AsyncConnection, user_id: int, index: int) -> bool:
    """Delete the note at `index` of the list the date card shows. False if there is none.
    Does not commit."""
    await conn.execute("SELECT 1 FROM users WHERE id = %s FOR NO KEY UPDATE", (user_id,))
    notes = (await current_fields(conn, user_id)).get("style_notes", [])
    never_share = await never_share_for(conn, user_id)
    # The card's list: its owner's first name is no leak there (A31c).
    own_names = await _first_name(conn, user_id)
    shown = [note for note in notes if not leaks(note, never_share, own_names)]
    if not 0 <= index < len(shown):
        return False
    notes.remove(shown[index])
    await set_field(conn, user_id, "style_notes", notes, "user")
    await profile_changed(conn, user_id)
    return True
