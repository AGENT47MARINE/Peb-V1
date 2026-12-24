"""Job handlers by kind. Later tasks add theirs to `HANDLERS`."""

import asyncio
import random
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any

from psycopg import AsyncConnection
from psycopg.rows import tuple_row

from pebblin_core import drops
from pebblin_core.activity import push
from pebblin_core.chat import answer_as_persona, store_fallback
from pebblin_core.config import Settings
from pebblin_core.dates.editor import write_trailer
from pebblin_core.dates.engine import TurnGuards
from pebblin_core.dates.runner import run_turn
from pebblin_core.dates.trailers import save_trailer, trailer_inputs
from pebblin_core.guards.entry import check_entry
from pebblin_core.guards.injection import InjectionClassifier
from pebblin_core.guards.output import OutputChecker
from pebblin_core.guards.pii import CompositePiiDetector, MlPiiDetector, RegexPiiDetector
from pebblin_core.guards.toxicity import ToxicityClassifier
from pebblin_core.jobs import Job, Priority, enqueue
from pebblin_core.matching.intents import persona_decides
from pebblin_core.persona.build import build_date_card, current_input_hash
from pebblin_core.persona.style_notes import update_style_notes
from pebblin_core.persona.vectors import Embedder, refresh_user_vectors
from pebblin_core.photos.cpu_models import NsfwClassifier
from pebblin_core.photos.tagging import PhotoTagger, SiglipShortlister, TagResult
from pebblin_core.premiere import run_review


@dataclass
class CpuModels:
    """The in-process models. Each loads on first use."""

    nsfw: NsfwClassifier
    shortlister: SiglipShortlister


@dataclass
class Deps:
    """What handlers and ticks share. Models stay None until first needed."""

    settings: Settings
    llm: Any = None  # the pebblin_core.llm gateway
    cpu_models: CpuModels | None = None
    embedder: Embedder | None = None
    turn_guards: TurnGuards | None = None


# A handler commits its own writes before any NOTIFY; what it leaves open is committed
# when it returns and rolled back when it raises.
Handler = Callable[[AsyncConnection, Job, Deps], Awaitable[None]]

HANDLERS: dict[str, Handler] = {}

# photo.tag

# Pending photos whose owner allows analysis.
_TO_TAG = """
SELECT p.id, p.user_id, p.path FROM interest_photos p JOIN users u ON u.id = p.user_id
WHERE p.status = 'pending' AND coalesce((u.consents->>'photo_analysis')::boolean, false)
"""


async def tag_photo(conn: AsyncConnection, job: Job, deps: Deps) -> None:
    """Suggest tags for one interest photo.

    The photo may be deleted, or the consent withdrawn, before or while the models run:
    then nothing is stored.
    """
    photo_id = job.payload["photo_id"]
    async with conn.transaction():
        cur = conn.cursor(row_factory=tuple_row)
        await cur.execute(f"{_TO_TAG} AND p.id = %s", (photo_id,))
        row = await cur.fetchone()
    if row is None:
        return
    _, user_id, path = row
    try:
        img = await asyncio.to_thread(Path(path).read_bytes)
    except FileNotFoundError:  # being deleted right now
        return
    # No transaction is open while the models run.
    tagger = PhotoTagger(deps.cpu_models.nsfw, deps.cpu_models.shortlister, deps.llm)
    await _store_tags(conn, user_id, photo_id, await tagger.tag(img))


async def _store_tags(
    conn: AsyncConnection, user_id: int, photo_id: int, result: TagResult
) -> None:
    async with conn.transaction():
        cur = conn.cursor(row_factory=tuple_row)
        # The lock a consent change takes, so it cannot slip between this check and the writes.
        await cur.execute(
            "SELECT coalesce((consents->>'photo_analysis')::boolean, false) FROM users "
            "WHERE id = %s FOR NO KEY UPDATE",
            (user_id,),
        )
        row = await cur.fetchone()
        if row is None or not row[0]:
            return
        await cur.execute(
            "UPDATE interest_photos SET status = %s, caption = %s "
            "WHERE id = %s AND status = 'pending'",
            (result.status, result.caption, photo_id),
        )
        if cur.rowcount == 0 or result.status != "tagged":
            return
        for tag_id in result.tag_ids:
            # A tag the user has already accepted or rejected keeps that verdict.
            await cur.execute(
                "INSERT INTO photo_tags (user_id, photo_id, tag_id, status, source) "
                "VALUES (%(user)s, %(photo)s, %(tag)s, coalesce("
                "(SELECT status FROM photo_tags WHERE user_id = %(user)s AND tag_id = %(tag)s "
                "LIMIT 1), 'suggested'), 'photo')",
                {"user": user_id, "photo": photo_id, "tag": tag_id},
            )
        await push(conn, user_id, "tags_ready", {"photo_id": photo_id})


HANDLERS["photo.tag"] = tag_photo


async def requeue_pending_photos(conn: AsyncConnection) -> None:
    """Queue every pending photo that has no live job, e.g. because its job died."""
    cur = conn.cursor(row_factory=tuple_row)
    await cur.execute(_TO_TAG)
    for photo_id, _, _ in await cur.fetchall():
        await enqueue(
            conn, "photo.tag", {"photo_id": photo_id}, Priority.PHOTO, dedupe_key=f"tag:{photo_id}"
        )


# card.build, vectors.refresh

MAX_BUILDS = 3  # in one job, while the inputs keep changing


async def _release_key(conn: AsyncConnection, job_id: int) -> bool:
    """Let later requests queue their own job, and return this job's latest `provisional`.

    Done before any input is read. It waits for a request that has joined this job to
    commit, so what that request wrote is read too.
    """
    async with conn.transaction():
        cur = conn.cursor(row_factory=tuple_row)
        await cur.execute(
            "UPDATE jobs SET dedupe_key = NULL WHERE id = %s "
            "RETURNING (payload->>'provisional')::boolean",
            (job_id,),
        )
        (provisional,) = await cur.fetchone()
    return provisional


async def build_card(conn: AsyncConnection, job: Job, deps: Deps) -> None:
    """Build until the card matches the inputs as they are now (A32)."""
    user_id = job.payload["user_id"]
    provisional = await _release_key(conn, job.id)
    for _ in range(MAX_BUILDS):
        card = await build_date_card(conn, user_id, deps.llm, provisional=provisional)
        if await current_input_hash(conn, user_id) == card.hash:
            return
    await enqueue(
        conn,
        "card.build",
        {"user_id": user_id, "provisional": provisional},
        Priority.CARD_BUILD,
        dedupe_key=f"card:{user_id}:r{job.id}",
    )


async def refresh_vectors(conn: AsyncConnection, job: Job, deps: Deps) -> None:
    await _release_key(conn, job.id)
    await refresh_user_vectors(conn, job.payload["user_id"], deps.embedder)


HANDLERS["card.build"] = build_card
HANDLERS["vectors.refresh"] = refresh_vectors


# date.turn


def load_turn_guards() -> TurnGuards:
    """The CPU models that check every date turn before it is saved. Slow: loads models."""
    detector = CompositePiiDetector(RegexPiiDetector(), MlPiiDetector())
    return TurnGuards(OutputChecker(detector), InjectionClassifier(), ToxicityClassifier())


async def _turn_guards(deps: Deps) -> TurnGuards:
    if deps.turn_guards is None:
        deps.turn_guards = await asyncio.to_thread(load_turn_guards)
    return deps.turn_guards


async def date_turn(conn: AsyncConnection, job: Job, deps: Deps) -> None:
    guards = await _turn_guards(deps)
    payload = job.payload
    await run_turn(
        conn, payload["date_id"], payload["idx"], deps.llm, guards,
        wait=payload.get("wait", 0),
    )


HANDLERS["date.turn"] = date_turn

# style.notes


async def style_notes(conn: AsyncConnection, job: Job, deps: Deps) -> None:
    await _release_key(conn, job.id)  # a correction made from here on queues its own job
    guards = await _turn_guards(deps)  # the same CPU models as the entry checks use
    check = partial(
        check_entry,
        detector=guards.checker.detector,
        injection=guards.injection,
        toxicity=guards.toxicity,
    )
    await update_style_notes(conn, job.payload["user_id"], deps.llm, check=check)


HANDLERS["style.notes"] = style_notes


# synthetic.decide

DECIDE_RNG = random.Random()  # tests replace it


async def synthetic_decide(conn: AsyncConnection, job: Job, deps: Deps) -> None:
    """An AI persona answers a like (A19). Only the answer is stored, never the roll."""
    payload = job.payload
    await persona_decides(conn, payload["persona"], payload["other"], deps.settings, DECIDE_RNG)


HANDLERS["synthetic.decide"] = synthetic_decide


# trailer.write (importing the trailers module registers the short kind's done handler)


async def trailer_write(conn: AsyncConnection, job: Job, deps: Deps) -> None:
    """Write a done short date's trailer. The editor runs with no transaction open; the
    save then checks again that the date is still done and the pair still together."""
    date_id = job.payload["date_id"]
    inputs = await trailer_inputs(conn, date_id)
    if inputs is None:
        return
    result = await write_trailer(
        deps.llm,
        inputs.turns,
        inputs.card_a,
        inputs.card_b,
        guards=await _turn_guards(deps),  # the same output checks as a date turn
        ns_a=inputs.ns_a,
        ns_b=inputs.ns_b,
    )
    await save_trailer(conn, date_id, result)


HANDLERS["trailer.write"] = trailer_write


# persona.reply


async def persona_reply(conn: AsyncConnection, job: Job, deps: Deps) -> None:
    """An AI persona answers its chat."""
    await _release_key(conn, job.id)  # a message sent from here on queues its own reply
    guards = await _turn_guards(deps)  # the same CPU models as date turns are checked with
    await answer_as_persona(
        conn, job.payload["chat_id"], deps.llm, guards.checker, guards.toxicity
    )


HANDLERS["persona.reply"] = persona_reply


async def persona_fallback(conn: AsyncConnection, job: Job, deps: Deps) -> None:
    """A neutral line answers a chat whose reply job died twice. No model: a failure backs
    off like any other job's."""
    await store_fallback(conn, job.payload["chat_id"])


HANDLERS["persona.fallback"] = persona_fallback


# premiere.review


async def premiere_review(conn: AsyncConnection, job: Job, deps: Deps) -> None:
    guards = await _turn_guards(deps)  # the editor's text passes the same checks as a turn
    await run_review(conn, job.payload["date_id"], deps.llm, guards)


HANDLERS["premiere.review"] = premiere_review


# drop.prepare, drop.first (the ticks that queue them are in the scheduler)


async def drop_prepare(conn: AsyncConnection, job: Job, deps: Deps) -> None:
    await drops.run_prepare(conn, job.payload, datetime.now(UTC))


async def drop_first(conn: AsyncConnection, job: Job, deps: Deps) -> None:
    await drops.run_first_drop(conn, job.payload, datetime.now(UTC))


HANDLERS["drop.prepare"] = drop_prepare
HANDLERS["drop.first"] = drop_first
