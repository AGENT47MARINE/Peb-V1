"""Advisory locks that several modules take, kept here so none of them imports another to
share one.

Lock order across the code base: the pair lock, then dates, then the chat, then Watch
together sessions, then drop items; and a user's row, then the chat, then a premiere's
reactions lock. Take them in that order and never the other way round.
"""

from psycopg import AsyncConnection


def pair_key(a: int, b: int) -> str:
    """The pair's lock key, the same whichever order the two are given in."""
    low, high = sorted((a, b))
    return f"pair:{low}:{high}"


async def lock_pair(conn: AsyncConnection, a: int, b: int) -> None:
    """Make changes to one pair take turns until the transaction ends: likes, blocks, an
    unmatch, a trailer's save and a premiere's start. Take it before any row lock. Taking it
    again in the same transaction is free."""
    await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (pair_key(a, b),))
