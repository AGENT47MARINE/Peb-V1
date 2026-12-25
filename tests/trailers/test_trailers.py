"""Trailers: what a short date's end queues, and the `trailer.write` job (spec 5.5, 5.6)."""

import subprocess
import sys
import textwrap

import pytest
from psycopg.types.json import Jsonb

from helpers import TEST_DSN, all_, save_fresh_card
from pebblin_api.privacy import assert_no_private
from pebblin_core.activity import push_all
from pebblin_core.chat import unmatch
from pebblin_core.dates.editor import Quote, TrailerDraft
from pebblin_core.dates.runner import MAX_CARD_WAITS, start_date
from pebblin_core.dates.trailers import enqueue_trailer, on_short_done, trailer_view
from pebblin_core.jobs import MAX_ATTEMPTS, Priority, enqueue
from pebblin_core.llm.fake import FakeLLM
from pebblin_core.llm.types import Role
from pebblin_core.matching.intents import block
from pebblin_core.matching.modes import on_mode_change
from pebblin_worker.main import run_once
from trailers_helpers import (
    CONTENT,
    DRAFT,
    FLAGGED_TURN,
    ICEBREAKER,
    QUOTES,
    SIGNALS,
    EditorMeanwhile,
    activity,
    chat_icebreaker,
    consents,
    created,
    done_short_date,
    flagged,
    insert_drop,
    insert_item,
    item_of,
    item_order,
    line,
    open_chat,
    set_intent,
    trailer_jobs,
    trailer_row,
    worker,
)


async def short_done(pool, date_id: int) -> None:
    """The short kind's done handler, committed as the runner's last turn commits it."""
    async with pool.connection() as conn:
        await on_short_done(conn, date_id)


async def run_all(pool, deps) -> int:
    """Run every due job; return how many ran."""
    ran = 0
    while await run_once(pool, deps, "test"):
        ran += 1
    return ran


async def test_trailer_marks_flagged_turns(pool, db, pair, deps, fake_editor):
    a, b = pair
    d = await done_short_date(db, a, b)
    await short_done(pool, d)  # no drop is being prepared, so it is queued at once
    assert await trailer_jobs(db) == [({"date_id": d}, Priority.TRAILER, f"trailer:{d}")]

    assert await run_all(pool, deps) == 1

    [call] = fake_editor.calls
    assert (call.role, call.schema) == (Role.EDITOR, TrailerDraft)
    content, signals = await trailer_row(db, d)
    assert content == CONTENT  # the flagged line is never quoted
    assert signals == SIGNALS.model_dump()  # stored for the validity tests
    assert await flagged(db, d) == [FLAGGED_TURN]


async def test_ask_send_bumps_item_and_pushes(pool, db, person, deps):
    a, b = await person("Asha", ai_mode="ask"), await person("Ravi")
    c = await person("Kiran")
    d = await done_short_date(db, a, b)
    drop = await insert_drop(db, a, prepared=True, delivered=True)
    await set_intent(db, a, b, "sent_agent")  # "Send my agent" on Ravi's plain card
    sent = await insert_item(db, a, b, "preparing", d, drop_id=drop, days_old=3)
    newer = await insert_item(db, a, c, "plain", None, drop_id=drop, days_old=1)
    mirror = await insert_item(db, b, a, "preparing", d, days_old=3)
    mirror_created = await created(db, mirror)
    assert await item_order(db, a) == [newer, sent]

    await short_done(pool, d)  # its drop was delivered long ago: queued at once
    assert await run_all(pool, deps) == 1

    assert await item_of(db, sent) == ("trailer", d)
    assert await item_order(db, a) == [sent, newer]  # moved to the top as "Trailer ready"
    [(kind, payload)] = await activity(db, a)
    assert (kind, payload) == ("trailer_ready", {"item_id": sent, "date_id": d})
    assert_no_private(payload)
    # Ravi sent no agent: his item turns into a trailer card where it is, unannounced.
    assert await item_of(db, mirror) == ("trailer", d)
    assert await created(db, mirror) == mirror_created
    assert await activity(db, b) == []


@pytest.mark.parametrize("prepared", [False, True], ids=["preparing", "late"])
async def test_batch_dates_wait_for_drop(pool, db, pair, prepared):
    a, b = pair
    d = await done_short_date(db, a, b)
    drop = await insert_drop(db, a, prepared=prepared, delivered=False)
    await insert_item(db, a, b, "preparing", d, drop_id=drop)
    await insert_item(db, b, a, "preparing", d)  # the mirror item

    await short_done(pool, d)

    job = ({"date_id": d}, Priority.TRAILER, f"trailer:{d}")
    # While the drop is prepared, its batch queues the trailers together (A21); a date
    # that ends after its batch is queued at once.
    assert await trailer_jobs(db) == ([job] if prepared else [])
    async with pool.connection() as conn:
        await enqueue_trailer(conn, d)  # as the batch queues it
    assert await trailer_jobs(db) == [job]  # never twice


async def test_view_model_has_label_and_no_private(db, pair):
    a, b = pair
    d = await done_short_date(db, a, b)
    assert await trailer_view(db, d) is None  # not written yet
    [(trailer_id,)] = await all_(
        db,
        "INSERT INTO trailers (date_id, content, signals) VALUES (%s, %s, %s) RETURNING id",
        (d, Jsonb(CONTENT), Jsonb(SIGNALS.model_dump())),
    )

    view = (await trailer_view(db, d)).model_dump(mode="json")

    assert view == {
        "trailer_id": trailer_id,
        "date_id": d,
        "best_lines": [
            {"speaker_name": "Asha", "text": QUOTES[0].text},
            {"speaker_name": "Ravi", "text": QUOTES[1].text},
            {"speaker_name": "Ravi", "text": QUOTES[2].text},
        ],
        "why_click": "You both like chai.",
        "worth_knowing": None,
        "icebreaker": ICEBREAKER,
        "label": "AI-generated from your agents' date",
    }
    assert_no_private(view)


async def mode_change(pool, a: int, b: int) -> None:
    """Ravi switches to Off."""
    async with pool.connection() as conn:
        await on_mode_change(conn, b, consents("scout"), consents("off"))


async def block_pair(pool, a: int, b: int) -> None:
    """Ravi blocks Asha."""
    async with pool.connection() as conn:
        await block(conn, b, a)


@pytest.mark.parametrize("when", ["queued", "writing"])
@pytest.mark.parametrize(
    "withdraw,item_status",
    [(mode_change, "plain"), (block_pair, "withdrawn")],
    ids=["mode_change", "block"],
)
async def test_withdrawn_while_trailer_pending_publishes_nothing(
    pool, db, person, when, withdraw, item_status
):
    """Review Focus 2: a mode change or a block after the date is done, before or while the
    editor writes. No trailer is stored or announced, and both items stay plain cards."""
    a, b = await person("Asha", ai_mode="ask"), await person("Ravi")
    d = await done_short_date(db, a, b)
    await set_intent(db, a, b, "sent_agent")
    sent = await insert_item(db, a, b, "preparing", d)
    mirror = await insert_item(db, b, a, "preparing", d)
    await short_done(pool, d)
    if when == "queued":
        await withdraw(pool, a, b)
        editor = FakeLLM([DRAFT])
    else:
        editor = EditorMeanwhile([DRAFT], lambda: withdraw(pool, a, b))

    assert await run_all(pool, worker(editor)) == 1

    # A date withdrawn before its job reads it costs no model time.
    assert len(editor.calls) == (0 if when == "queued" else 1)
    assert await trailer_row(db, d) is None
    assert await flagged(db, d) == []
    assert await item_of(db, sent) == (item_status, None)
    assert await item_of(db, mirror) == (item_status, None)
    assert await activity(db, a) == [] and await activity(db, b) == []


async def unmatch_pair(pool, a: int, b: int) -> None:
    """Ravi unmatches Asha."""
    async with pool.connection() as conn:
        await unmatch(conn, await open_chat(conn, a, b), b)


@pytest.mark.parametrize("withdraw", [mode_change, block_pair, unmatch_pair])
async def test_a_withdrawn_trailer_leaves_the_activity_feed(pool, db, person, withdraw):
    """T22#4: "Trailer ready" stayed in Activity and led to a card without its trailer."""
    a, b = await person("Asha", ai_mode="ask"), await person("Ravi", ai_mode="ask")
    c = await person("Kiran")
    d, other = await done_short_date(db, a, b), await done_short_date(db, a, c)
    async with pool.connection() as conn:
        await push_all(conn, [
            (a, "trailer_ready", {"item_id": 1, "date_id": d}),
            (b, "trailer_ready", {"item_id": 2, "date_id": d}),
            (a, "trailer_ready", {"item_id": 3, "date_id": other}),
            (a, "premiere_ready", {"date_id": d, "chat_id": 1}),  # not a trailer's row
        ])

    await withdraw(pool, a, b)

    assert await activity(db, a) == [
        ("trailer_ready", {"item_id": 3, "date_id": other}),
        ("premiere_ready", {"date_id": d, "chat_id": 1}),
    ]
    assert await activity(db, b) == []


async def test_already_chatting_stores_icebreaker_without_push(pool, db, pair, deps):
    a, b = pair
    d = await done_short_date(db, a, b)
    # Asha liked Ravi's plain card and he liked hers, so their chat opened at once.
    await set_intent(db, a, b, "interested")
    await set_intent(db, b, a, "interested")
    chat = await open_chat(db, a, b)
    item = await insert_item(db, a, b, "preparing", d)

    await short_done(pool, d)
    assert await run_all(pool, deps) == 1

    assert (await trailer_row(db, d))[0] == CONTENT
    assert await chat_icebreaker(db, chat) == ICEBREAKER
    assert await item_of(db, item) == ("trailer", d)  # shown, though chat didn't wait for it
    assert await activity(db, a) == [] and await activity(db, b) == []


async def test_only_open_items_still_linked_to_the_date_become_trailers(pool, db, person, deps):
    a, b, c = await person("Asha"), await person("Ravi"), await person("Kiran")
    d = await done_short_date(db, a, b)
    other = await done_short_date(db, c, a, status="running")
    shown = await insert_item(db, b, a, "preparing", d)
    passed = await insert_item(db, a, b, "acted", None)  # unlinked when Asha passed
    late = await insert_item(db, a, b, "plain", d)  # delivered as a plain card at drop hour
    expired = await insert_item(db, a, b, "expired", d)
    elsewhere = await insert_item(db, c, a, "preparing", other)

    await short_done(pool, d)
    assert await run_all(pool, deps) == 1

    assert await item_of(db, shown) == ("trailer", d)
    assert await item_of(db, passed) == ("acted", None)
    # The date ended after the drop showed Asha a plain card: she is shown the trailer.
    assert await item_of(db, late) == ("trailer", d)
    assert await activity(db, a) == []  # she sent no agent, so nothing is announced
    assert await item_of(db, expired) == ("expired", d)
    assert await item_of(db, elsewhere) == ("preparing", other)


@pytest.mark.parametrize("case", ["synthetic", "undelivered"])
async def test_trailer_ready_only_for_a_delivered_send_to_a_person(pool, db, person, deps, case):
    """AI personas have no phone. An item in a drop not yet delivered is announced by the
    drop itself."""
    a = await person("Asha", ai_mode="ask", is_synthetic=case == "synthetic")
    b = await person("Ravi")
    d = await done_short_date(db, a, b)
    await set_intent(db, a, b, "sent_agent")
    drop = await insert_drop(db, a, prepared=True, delivered=case != "undelivered")
    item = await insert_item(db, a, b, "preparing", d, drop_id=drop, days_old=3)
    before = await created(db, item)

    await short_done(pool, d)
    assert await run_all(pool, deps) == 1

    assert await item_of(db, item) == ("trailer", d)
    assert await created(db, item) == before
    assert await activity(db, a) == []


async def test_a_second_trailer_job_changes_nothing(pool, db, person, deps):
    a, b = await person("Asha", ai_mode="ask"), await person("Ravi")
    d = await done_short_date(db, a, b)
    await set_intent(db, a, b, "sent_agent")
    sent = await insert_item(db, a, b, "preparing", d)
    await short_done(pool, d)
    assert await run_all(pool, deps) == 1

    async with pool.connection() as conn:
        await enqueue_trailer(conn, d)  # one job per date: no second
        assert await trailer_jobs(conn) == []
        await enqueue(conn, "trailer.write", {"date_id": d}, Priority.TRAILER)
    again = FakeLLM([])
    assert await run_all(pool, worker(again)) == 1

    assert again.calls == []
    assert await all_(db, "SELECT status FROM jobs WHERE kind = 'trailer.write'") == [
        ("done",),
        ("done",),
    ]
    assert (await trailer_row(db, d))[0] == CONTENT
    assert await activity(db, a) == [("trailer_ready", {"item_id": sent, "date_id": d})]


# --- no trailer after all: plain cards (Review Focus 3) ---

OLLAMA_DOWN = ConnectionError("Ollama refused the connection")


async def run_until_dead(pool, db, llm) -> None:
    """Run the one queued job MAX_ATTEMPTS times, skipping its back-off, until it is dead."""
    for _ in range(MAX_ATTEMPTS):
        await db.execute("UPDATE jobs SET run_after = now() WHERE status = 'queued'")
        assert await run_once(pool, worker(llm), "test")


async def test_a_dead_trailer_job_leaves_plain_cards(pool, db, person):
    """The editor stays unreachable, so the job dies. A drop at its hour leaves an Ask-me-first
    send alone (A21), so without this the item would stay "preparing" until it expired."""
    a, b = await person("Asha", ai_mode="ask"), await person("Ravi")
    d = await done_short_date(db, a, b)
    await set_intent(db, a, b, "sent_agent")
    drop = await insert_drop(db, a, prepared=True, delivered=True)
    sent = await insert_item(db, a, b, "preparing", d, drop_id=drop)
    mirror = await insert_item(db, b, a, "preparing", d)
    await short_done(pool, d)
    editor = FakeLLM([OLLAMA_DOWN] * MAX_ATTEMPTS)

    await run_until_dead(pool, db, editor)

    assert len(editor.calls) == MAX_ATTEMPTS
    assert await all_(db, "SELECT status FROM jobs WHERE kind = 'trailer.write'") == [("dead",)]
    assert await item_of(db, sent) == ("plain", d)
    assert await item_of(db, mirror) == ("plain", d)
    assert await trailer_row(db, d) is None
    assert await activity(db, a) == [] and await activity(db, b) == []


@pytest.mark.parametrize("status", ["dead", "queued"])
async def test_a_trailer_written_after_its_job_died_is_not_stored(pool, db, person, status):
    """The laptop slept while the editor wrote, and the job was taken for lost. If that was
    its last attempt the cards are plain and may have been answered; if not, it is stored."""
    a, b = await person("Asha", ai_mode="ask"), await person("Ravi")
    d = await done_short_date(db, a, b)
    await set_intent(db, a, b, "sent_agent")
    sent = await insert_item(db, a, b, "plain", d)
    await short_done(pool, d)

    async def job_is_lost() -> None:
        await db.execute("UPDATE jobs SET status = %s WHERE kind = 'trailer.write'", (status,))

    await run_once(pool, worker(EditorMeanwhile([DRAFT], job_is_lost)), "test")

    stored = status != "dead"
    assert (await trailer_row(db, d) is not None) == stored
    assert await item_of(db, sent) == ("trailer" if stored else "plain", d)


async def test_a_trailer_without_a_line_is_not_published(pool, db, person):
    """T22#5: the editor's every quote was refused, and a "trailer" with no line in it was
    shown and announced. The cards become plain instead."""
    a, b = await person("Asha", ai_mode="ask"), await person("Ravi")
    d = await done_short_date(db, a, b)
    await set_intent(db, a, b, "sent_agent")
    drop = await insert_drop(db, a, prepared=True, delivered=True)
    sent = await insert_item(db, a, b, "preparing", d, drop_id=drop)
    mirror = await insert_item(db, b, a, "preparing", d)
    await short_done(pool, d)
    made_up = Quote(turn=0, speaker="a", text="Nobody ever said these words on the date")
    draft = DRAFT.model_copy(update={"best_lines": [made_up]})

    assert await run_all(pool, worker(FakeLLM([draft, draft]))) == 1  # asked once more

    assert await all_(db, "SELECT status FROM jobs WHERE kind = 'trailer.write'") == [("done",)]
    assert await trailer_row(db, d) is None
    assert await item_of(db, sent) == ("plain", d)
    assert await item_of(db, mirror) == ("plain", d)
    assert await activity(db, a) == [] and await activity(db, b) == []


@pytest.mark.parametrize("how", ["lost_turn", "no_card"])
async def test_a_failed_date_leaves_plain_cards(pool, db, person, how):
    """An Ask-me-first send whose date fails (A7) has no trailer to wait for."""
    a, b = await person("Asha", ai_mode="ask"), await person("Ravi")
    await set_intent(db, a, b, "sent_agent")
    if how == "lost_turn":
        await save_fresh_card(db, a)
        await save_fresh_card(db, b)
    async with pool.connection() as conn:
        d = await start_date(conn, "short", a, b)
    sent = await insert_item(db, a, b, "preparing", d)

    if how == "lost_turn":  # Ollama is down for every try of turn 0
        await run_until_dead(pool, db, FakeLLM([OLLAMA_DOWN] * MAX_ATTEMPTS))
    else:  # turn 0 has waited for date cards as long as it may (A32)
        await db.execute("DELETE FROM jobs")
        payload = {"date_id": d, "idx": 0, "wait": MAX_CARD_WAITS}
        await enqueue(db, "date.turn", payload, Priority.SHORT_TURN)
        assert await run_once(pool, worker(FakeLLM([])), "test")

    end_reason = "no_card" if how == "no_card" else None
    assert await all_(db, "SELECT status, end_reason FROM dates") == [("failed", end_reason)]
    assert await item_of(db, sent) == ("plain", d)
    assert await trailer_jobs(db) == []


async def test_a_process_that_only_runs_dates_still_queues_trailers(db, pair):
    """In a subprocess that never imported the trailers module: a short date's end loads it,
    so its done handler cannot be missed."""
    d = await done_short_date(db, *pair)
    code = textwrap.dedent(
        """
        import asyncio, sys
        import psycopg
        from pebblin_core.dates import runner
        from pebblin_core.winloop import use_selector_loop

        assert "short" not in runner.DONE_HANDLERS, "registered before any date ended"

        async def main(dsn, date_id):
            async with await psycopg.AsyncConnection.connect(dsn) as conn:
                await runner.on_date_done(conn, date_id)
                await conn.commit()

        use_selector_loop()
        asyncio.run(main(sys.argv[1], int(sys.argv[2])))
        """
    )
    result = subprocess.run(
        [sys.executable, "-c", code, TEST_DSN, str(d)], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr
    assert await trailer_jobs(db) == [({"date_id": d}, Priority.TRAILER, f"trailer:{d}")]


async def test_a_sent_agent_date_ends_with_its_trailer(pool, db, person):
    """The whole path in the worker: eight turns, the short kind's done handler, the job."""
    a, b = await person("Asha", ai_mode="ask"), await person("Ravi")
    await save_fresh_card(db, a)
    await save_fresh_card(db, b)
    await set_intent(db, a, b, "sent_agent")
    async with pool.connection() as conn:
        d = await start_date(conn, "short", a, b)
    item = await insert_item(db, a, b, "preparing", d)  # linked as the drop's like does
    said = line(0).response.removeprefix("Honestly, ").removesuffix(".")
    draft = DRAFT.model_copy(
        update={"flags": [], "best_lines": [Quote(turn=0, speaker="a", text=said)]}
    )
    # The cards share no interest, so the editor is asked once more about why_click.
    llm = FakeLLM([*map(line, range(8)), draft, draft])

    assert await run_all(pool, worker(llm)) == 9  # eight turns, then the trailer

    content, _ = await trailer_row(db, d)
    assert content["best_lines"] == [{"turn": 0, "speaker": "a", "text": said}]
    assert content["icebreaker"] == ICEBREAKER
    assert await item_of(db, item) == ("trailer", d)
    assert await activity(db, a) == [("trailer_ready", {"item_id": item, "date_id": d})]


def test_the_worker_registers_the_short_done_handler():
    """In a subprocess, where nothing but the worker has imported the trailers module."""
    code = (
        "import pebblin_worker.main; "
        "from pebblin_core.dates.runner import DONE_HANDLERS; "
        "handler = DONE_HANDLERS.get('short'); "
        "assert handler is not None, 'none'; "
        "assert (handler.__module__, handler.__name__) == "
        "('pebblin_core.dates.trailers', 'on_short_done'), handler"
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_trailers_module_imports_no_model_code():
    """The API builds the trailer view from it (A10, A33)."""
    code = (
        "import pebblin_core.dates.trailers, sys; "
        "assert 'pebblin_core.llm' not in sys.modules, 'llm'; "
        "assert 'spacy' not in sys.modules, 'spacy'"
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


async def test_the_view_masks_what_a_never_share_list_holds_now(db, pair):
    # Item 9: a value added to a never-share list after the trailer was written is masked
    # when the trailer is read: the line goes, and editor text falls back.
    from pebblin_core.dates.editor import FALLBACK_ICEBREAKER
    from pebblin_core.guards.pii import PiiSpan
    from pebblin_core.persona.store import add_never_share

    a, b = pair
    d = await done_short_date(db, a, b)
    content = {**CONTENT, "worth_knowing": "Ravi had Sinhagad on his mind.",
               "why_click": "You both love masala chai."}
    await all_(
        db, "INSERT INTO trailers (date_id, content, signals) VALUES (%s, %s, %s) RETURNING id",
        (d, Jsonb(content), Jsonb(SIGNALS.model_dump())),
    )
    await add_never_share(db, b, [PiiSpan("Sinhagad Road", "address", 0, 13, False)])
    # Two of its words in a row: "masala" alone is an everyday word (C1).
    await add_never_share(db, a, [PiiSpan("Masala Chai Co", "employer", 0, 14, False)])

    view = await trailer_view(db, d)

    assert [x.text for x in view.best_lines] == [QUOTES[1].text, QUOTES[2].text]
    assert view.why_click == "Take a look at what they said."
    assert view.worth_knowing is None
    assert view.icebreaker == ICEBREAKER  # clean, so kept
    assert FALLBACK_ICEBREAKER != ICEBREAKER


async def test_the_view_never_masks_the_two_first_names(db, pair):
    from pebblin_core.guards.pii import PiiSpan
    from pebblin_core.persona.store import add_never_share

    a, b = pair
    d = await done_short_date(db, a, b)
    content = {**CONTENT, "why_click": "Asha and Ravi both like chai."}
    await all_(
        db, "INSERT INTO trailers (date_id, content, signals) VALUES (%s, %s, %s) RETURNING id",
        (d, Jsonb(content), Jsonb(SIGNALS.model_dump())),
    )
    await add_never_share(db, b, [PiiSpan("Asha Zorvathi", "name", 0, 13, False)])

    assert (await trailer_view(db, d)).why_click == "Asha and Ravi both like chai."


def test_the_views_fallbacks_are_the_editors():
    from pebblin_core.dates import editor, trailers

    assert trailers.MASKED_WHY_CLICK == editor._NOTHING_SHARED
    assert trailers.MASKED_ICEBREAKER == editor.FALLBACK_ICEBREAKER
