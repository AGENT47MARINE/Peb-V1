"""Plain helpers shared by tests: `from helpers import all_`."""

import os

from psycopg.types.json import Jsonb

TEST_DSN = os.environ.get(
    "PEBBLIN_TEST_DATABASE_URL",
    "postgresql://pebblin:pebblin@127.0.0.1:5433/pebblin_test",
)


async def all_(conn, query: str, params=None) -> list[tuple]:
    return await (await conn.execute(query, params)).fetchall()


async def save_fresh_card(
    conn, user_id: int, *, version: int = 1, provisional: bool = False
) -> int:
    """Save a date card built from the user's profile as it is now, without a model.
    The user needs a birth date. Returns the card's row id."""
    from pebblin_core.persona.build import card_inputs, current_input_hash
    from pebblin_core.persona.card import DateCard

    inputs, _ = await card_inputs(conn, user_id)
    card_hash = await current_input_hash(conn, user_id)
    card = DateCard(**inputs, style_summary="Warm, a little dry.", version=version, hash=card_hash)
    [(card_id,)] = await all_(
        conn,
        "INSERT INTO date_cards (user_id, version, provisional, card, hash) "
        "VALUES (%s, %s, %s, %s, %s) RETURNING id",
        (user_id, version, provisional, Jsonb(card.model_dump()), card_hash),
    )
    return card_id
