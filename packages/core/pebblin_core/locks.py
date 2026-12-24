"""Advisory locks that several modules take, kept here so none of them imports another to
share one; and the order every lock in the code base is taken in.

Three chains, and a last lock. Take locks along them, never back up one:

1. **Users' rows, then the pair lock.** `act`, `act_on_liker` and the dev routes lock the
   acting user's row (`lock_user`), and the target's `FOR SHARE` where its mode matters,
   before `lock_pair`. Several users' rows are locked in id order.
2. **The pair lock, then dates (D), then the chat (C), then Watch together sessions (S),
   then drop items (DI).** `block`, `unmatch`, a trailer's save, a premiere's start and
   retry, and a mode change (`on_mode_change`). Several rows of one table are locked in
   one statement, in id order (`... WHERE id IN (SELECT ... ORDER BY id FOR UPDATE)`):
   dates in `_WITHDRAWABLE` and `_close_batch`, drop items in `deliver`, `block`,
   `unmatch`, `on_mode_change`, `follow_up`, `tick_expire` and `release_items`. A drop's row comes before
   its dates (`deliver`, `_close_batch`).
3. **A user's row, then the chat, then a premiere's reactions.** Sending a message,
   reactions and the recap's refresh; a persona reply's tell locks the person's row
   `FOR KEY SHARE` and then the chat `FOR SHARE`.

**Last of all, a user's activity lock** (`activity.push`), after every lock of any chain, and
several users' in id order (`activity.push_all`). Nothing waits on a lock while it holds one,
so it cannot be part of a deadlock. That is why `act` and `lapse_invites` can hand their
pushes to a caller that has more to lock.

Safe inversions, which cannot deadlock against the chains:

- `FOR KEY SHARE` on a user's row, taken by any insert that references it (an activity
  push, say) after other locks, conflicts only with `FOR UPDATE` on that row: account
  deletion, which takes the user's row first and then its drops, dates, chats and drop
  items in id order, and tries again if Postgres still picks it to break a deadlock.
- The runner holds a date `FOR NO KEY UPDATE` while it saves a turn and then reads the
  drop: `_close_batch` takes the batch's live dates `FOR SHARE` in id order and only
  waits for that turn; it never holds a date the turn needs.
- Locks taken in separate transactions (a review's read, then its write after the model
  call) never wait on each other while the model runs.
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
