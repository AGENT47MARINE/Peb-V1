"""The premiere routes: nothing shown before the editor's review, Watch together paced by the
server's clock, solo playback, reactions and the recap."""

import asyncio
from datetime import datetime, timedelta

import httpx

from date_fixtures import PING_LINES, SseReader, auth, parse_sse, session_for
from helpers import all_
from pebblin_api import sse
from pebblin_core import premiere
from pebblin_core.premiere import current_line
from premiere_fixtures import ASK, insert_premiere, insert_session, review

UNAVAILABLE = "Watch together isn't available for this chat"
WITHHELD = "[message withheld]"
N = 12
RAVI = {"first_name": "Ravi", "is_synthetic": False}
TESS = {"first_name": "Tess", "is_synthetic": False}


def parse(stamp: str) -> datetime:
    return datetime.fromisoformat(stamp)


async def react(client, date_id: int, token: str, turn_idx: int, kind: str) -> httpx.Response:
    return await client.post(
        f"/premieres/{date_id}/reactions",
        headers=auth(token),
        json={"turn_idx": turn_idx, "kind": kind},
    )


# --- nothing before the review ---


async def test_premiere_lines_wait_for_the_review(client, db, premiere_pair):
    p = premiere_pair
    date_id = await insert_premiere(db, p.tester, p.other, reviewed=False)
    me = auth(p.token)

    response = await client.get(f"/premieres/{date_id}", headers=me)
    assert response.status_code == 200
    # 8 more turns may come at 5.6 s each, then the editor's swap (115 s) and its review
    # (90 s, a trailer's time): 250 s, so 5 minutes, and 1 for the rounding.
    assert response.json() == {
        "status": "generating",
        "title": "Planning a weekend trip",
        "them": RAVI,
        "eta_min": 6,
        "can_watch_together": True,
        "note": None,
        "session": None,
    }
    blocked = [
        client.get(f"/dates/{date_id}/turns", headers=me),
        client.get(f"/dates/{date_id}/stream", headers=me),
        client.post(f"/premieres/{date_id}/solo", headers=me),
        client.post(f"/premieres/{date_id}/together", headers=me),
        client.get(f"/premieres/{date_id}/reactions", headers=me),
        react(client, date_id, p.token, 0, "laugh"),
        client.get(f"/premieres/{date_id}/stream", headers=me),
        client.post(f"/premieres/{date_id}/finished", headers=me),
        client.get(f"/premieres/{date_id}/recap", headers=me),
    ]
    for call in blocked:
        assert (await call).status_code == 409

    await review(db, date_id)
    await db.execute(
        "UPDATE date_turns SET flagged_invented = true WHERE date_id = %s AND idx = 3", (date_id,)
    )
    turns = (await client.get(f"/dates/{date_id}/turns", headers=me)).json()
    assert len(turns) == N and [t["idx"] for t in turns if t["flagged"]] == [3]
    assert (await client.get(f"/premieres/{date_id}", headers=me)).json()["status"] == "ready"


async def test_premiere_view_when_ready(client, ready_premiere):
    response = await client.get(
        f"/premieres/{ready_premiere.params['date_id']}", headers=auth(ready_premiere.token)
    )
    assert response.json() == {
        "status": "ready",
        "title": "Planning a weekend trip",
        "them": RAVI,
        "eta_min": None,
        "can_watch_together": True,
        "note": None,
        "session": None,
    }


async def test_watch_together_unavailable_note(client, db, premiere_pair, ready_premiere):
    p, date_id = premiere_pair, ready_premiere.params["date_id"]
    await db.execute("UPDATE users SET watch_together = false WHERE id = %s", (p.other,))
    view = (await client.get(f"/premieres/{date_id}", headers=auth(p.token))).json()
    assert (view["can_watch_together"], view["note"]) == (False, UNAVAILABLE)

    response = await client.post(f"/premieres/{date_id}/together", headers=auth(p.token))
    assert response.status_code == 409 and response.json()["detail"] == UNAVAILABLE
    # Watching on your own still works.
    solo = await client.post(f"/premieres/{date_id}/solo", headers=auth(p.token))
    assert solo.status_code == 200


# --- Watch together ---


async def test_together_then_join(client, db, premiere_pair, ready_premiere, frozen_time):
    p, date_id = premiere_pair, ready_premiere.params["date_id"]
    response = await client.post(f"/premieres/{date_id}/together", headers=auth(p.token))
    assert response.status_code == 200
    session = response.json()
    assert parse(session.pop("server_now")) == frozen_time.now
    assert session == {
        "id": session["id"],
        "mode": "together",
        "status": "inviting",
        "started_at": None,
        "n": N,
        "line_seconds": 3.5,
        "you": "a",
        "by": "me",
    }
    again = await client.post(f"/premieres/{date_id}/together", headers=auth(p.token))
    assert again.json()["id"] == session["id"]
    assert await all_(db, "SELECT kind, payload FROM activity WHERE user_id = %s", (p.other,)) == [
        ("watch_invite", {"date_id": date_id, "session_id": session["id"]})
    ]

    theirs = (await client.get(f"/premieres/{date_id}", headers=auth(p.other_token))).json()
    assert (theirs["session"]["by"], theirs["session"]["you"]) == ("them", "b")

    join = f"/premieres/sessions/{session['id']}/join"
    assert (await client.post(join, headers=auth(p.token))).status_code == 409  # the inviter
    frozen_time.advance(seconds=30)
    joined = (await client.post(join, headers=auth(p.other_token))).json()
    assert joined["status"] == "playing"
    assert parse(joined["started_at"]) == frozen_time.now + timedelta(seconds=2)
    assert parse(joined["server_now"]) == frozen_time.now


async def test_join_after_the_window_410(client, invited_session, frozen_time):
    frozen_time.advance(seconds=61)
    response = await client.post(
        f"/premieres/sessions/{invited_session.params['session_id']}/join",
        headers=auth(invited_session.token),
    )
    assert response.status_code == 410


async def test_rejoin_at_current_line(client, playing_session, frozen_time):
    d = playing_session.params["date_id"]
    frozen_time.advance(seconds=10.5)
    s = (await client.get(f"/premieres/{d}", headers=auth(playing_session.token))).json()["session"]
    assert (s["status"], s["n"], s["line_seconds"]) == ("playing", N, 3.5)
    assert current_line(parse(s["started_at"]), parse(s["server_now"]), s["n"], 3.5) == 3


async def test_rejoin_shows_reactions_made_meanwhile(
    live_url, db, premiere_pair, playing_session, frozen_time
):
    p, d = premiere_pair, playing_session.params["date_id"]
    async with httpx.AsyncClient(base_url=live_url) as http:
        seen = (await react(http, d, p.token, 0, "love")).json()["id"]
        # While Ravi's phone was away, Tess reacted twice.
        missed = [(await react(http, d, p.token, i, "laugh")).json()["id"] for i in (2, 4)]
        frozen_time.advance(seconds=10.5)
        headers = {**auth(p.other_token), "Last-Event-ID": str(seen)}
        async with http.stream("GET", f"/premieres/{d}/stream", headers=headers) as response:
            reader = SseReader(response)
            await reader.connected()
            state = await reader.next_event()
            assert "event" not in state and "id" not in state  # unnamed, and keeps the last id
            assert state["data"]["type"] == "session"
            s = state["data"]["session"]
            assert current_line(parse(s["started_at"]), parse(s["server_now"]), N, 3.5) == 3
            replay = [await reader.next_event() for _ in missed]
            assert [int(e["id"]) for e in replay] == missed
            assert [e["data"] for e in replay] == [
                {
                    "type": "reaction", "id": rid, "turn_idx": i, "kind": "laugh", "by": "them",
                    "them": TESS,
                }
                for rid, i in zip(missed, (2, 4))
            ]
            # A reaction made now arrives live.
            live = (await react(http, d, p.token, 6, "cringe")).json()["id"]
            event = await reader.next_event()
            assert (int(event["id"]), event["data"]["by"]) == (live, "them")


async def test_the_watch_stream_pings_and_ends_with_its_session(
    live_url, db, premiere_pair, playing_session, monkeypatch
):
    """Final review D-I3 and C minor: a `ping` event while idle, and the stream ends once
    the session that opened it is signed out."""
    monkeypatch.setattr(sse, "KEEPALIVE_SECONDS", 0.05)
    p, d = premiere_pair, playing_session.params["date_id"]
    async with (
        httpx.AsyncClient(base_url=live_url) as http,
        http.stream("GET", f"/premieres/{d}/stream", headers=auth(p.token)) as response,
    ):
        reader = SseReader(response)
        await reader.connected()
        assert (await reader.next_event())["data"]["type"] == "session"
        assert await reader.next_raw() == PING_LINES
        await db.execute("DELETE FROM sessions WHERE token = %s", (p.token,))
        assert await reader.ended()


async def react_and_commit(pool, date_id: int, user_id: int, turn_idx: int, kind: str) -> int:
    async with pool.connection() as conn:
        return await premiere.add_reaction(conn, date_id, user_id, turn_idx, kind)


async def test_a_recap_reaches_an_open_stream(
    client, live_url, db, premiere_pair, ready_premiere, playing_session
):
    """T25#3: the other phone learned of a recap only by asking again."""
    p, d = premiere_pair, ready_premiere.params["date_id"]
    recap = {"data": {"type": "recap"}}  # no text and no counts: a cue to fetch it

    async def finish(token: str) -> None:
        (await client.post(f"/premieres/{d}/finished", headers=auth(token))).raise_for_status()

    async with httpx.AsyncClient(base_url=live_url, timeout=30) as http:
        async with http.stream(
            "GET", f"/premieres/{d}/stream", headers=auth(p.other_token)
        ) as response:
            stream = SseReader(response)
            assert (await stream.next_event())["data"]["type"] == "session"
            await finish(p.token)  # Tess's finish creates it; Ravi hears
            assert await stream.next_event() == recap
            # A reaction refreshes it: the reaction, then the cue.
            body = {"turn_idx": 1, "kind": "laugh"}
            sent = await client.post(f"/premieres/{d}/reactions", json=body, headers=auth(p.token))
            assert sent.status_code == 201
            assert (await stream.next_event())["data"]["type"] == "reaction"
            assert await stream.next_event() == recap
        # Created or refreshed while a phone was away: it hears on connecting.
        async with http.stream(
            "GET", f"/premieres/{d}/stream?after=99", headers=auth(p.other_token)
        ) as response:
            stream = SseReader(response)
            assert (await stream.next_event())["data"]["type"] == "session"
            assert await stream.next_event() == recap


async def test_concurrent_reactions_both_reach_the_stream(
    live_url, pool, premiere_pair, playing_session
):
    """Tess's reaction draws its id first, but Ravi's would commit first. A stream that saw
    Ravi's id first would skip Tess's for good, so Ravi's waits for hers."""
    p, d = premiere_pair, playing_session.params["date_id"]
    async with (
        httpx.AsyncClient(base_url=live_url) as http,
        http.stream("GET", f"/premieres/{d}/stream", headers=auth(p.token)) as response,
    ):
        reader = SseReader(response)
        await reader.connected()
        assert (await reader.next_event())["data"]["type"] == "session"

        async with pool.connection() as conn:
            async with conn.transaction():
                tess = await premiere.add_reaction(conn, d, p.tester, 0, "laugh")
                ravi_reacts = asyncio.create_task(react_and_commit(pool, d, p.other, 1, "love"))
                first = asyncio.create_task(reader.next_event())
                await asyncio.wait([first], timeout=1)
                # Had Ravi's committed now, the stream would have sent it, and moved past
                # Tess's id for good.
                assert not first.done()
                assert not ravi_reacts.done()  # it waits for Tess's to commit
        ravi = await ravi_reacts

        seen = [await first, await reader.next_event()]
        assert tess < ravi
        assert [(int(e["id"]), e["data"]["by"]) for e in seen] == [(tess, "me"), (ravi, "them")]


async def test_invite_lapse_reaches_the_inviter_stream(
    client, db, premiere_pair, ready_premiere, frozen_time
):
    p, date_id = premiere_pair, ready_premiere.params["date_id"]
    await client.post(f"/premieres/{date_id}/together", headers=auth(p.token))
    frozen_time.advance(seconds=61)

    # Before the tick records it: the window has passed, so the app sees the lapse now.
    stream = await client.get(f"/premieres/{date_id}/stream", headers=auth(p.token))
    state, done = parse_sse(stream.text)
    assert state["data"]["type"] == "session" and state["data"]["lapsed"] is True
    assert state["data"]["session"]["status"] == "lapsed"
    assert done == {"event": "done", "data": {"you": "a", "status": "lapsed"}}

    theirs = parse_sse(
        (await client.get(f"/premieres/{date_id}/stream", headers=auth(p.other_token))).text
    )
    assert theirs[0]["data"]["lapsed"] is False  # "They're not here right now" is the inviter's
    assert theirs[-1] == {"event": "done", "data": {"you": "b", "status": "lapsed"}}


async def test_stream_needs_a_session(client, ready_premiere):
    response = await client.get(
        f"/premieres/{ready_premiere.params['date_id']}/stream", headers=auth(ready_premiere.token)
    )
    assert response.status_code == 409


async def test_persona_joins_at_once(client, db, premiere_pair, make_users, frozen_time):
    [persona] = await make_users(1, is_synthetic=True, first_name="Mira", watch_together=True)
    date_id = await insert_premiere(db, premiere_pair.tester, persona)
    session = (
        await client.post(f"/premieres/{date_id}/together", headers=auth(premiere_pair.token))
    ).json()
    assert session["status"] == "playing"
    assert parse(session["started_at"]) == frozen_time.now + timedelta(seconds=2)
    view = (await client.get(f"/premieres/{date_id}", headers=auth(premiere_pair.token))).json()
    assert view["them"] == {"first_name": "Mira", "is_synthetic": True}  # the AI badge
    reactions = (
        await client.get(f"/premieres/{date_id}/reactions", headers=auth(premiere_pair.token))
    ).json()
    assert {r["kind"] for r in reactions} == {"love", "laugh", "so_me"}
    assert {r["by"] for r in reactions} == {"them"}
    assert all(r["them"]["is_synthetic"] for r in reactions)
    assert all(r["turn_idx"] % 2 == 1 for r in reactions)  # the persona's own agent's lines
    assert await all_(db, "SELECT id FROM activity") == []


# --- solo playback and reactions ---


async def test_solo_reactions_visible_to_other(client, db, premiere_pair, ready_premiere):
    p, date_id = premiere_pair, ready_premiere.params["date_id"]
    await db.execute(
        "UPDATE date_turns SET flagged_invented = true WHERE date_id = %s AND idx = 3", (date_id,)
    )
    response = await client.post(f"/premieres/{date_id}/solo", headers=auth(p.token))
    assert response.status_code == 200
    body = response.json()
    assert "secret thought" not in response.text
    assert body["line_seconds"] == 3.5
    assert [t["idx"] for t in body["turns"]] == list(range(N))
    assert [t["idx"] for t in body["turns"] if t["flagged"]] == [3]  # "not confirmed: ask them"
    assert {t["you"] for t in body["turns"]} == {"a"}

    made = (await react(client, date_id, p.token, 3, "love")).json()
    assert made == {"id": made["id"], "turn_idx": 3, "kind": "love", "by": "me", "them": RAVI}

    url = f"/premieres/{date_id}/reactions"
    theirs = (await client.get(url, headers=auth(p.other_token))).json()
    assert theirs == [
        {"id": made["id"], "turn_idx": 3, "kind": "love", "by": "them", "them": TESS}
    ]
    mine = (await client.get(url, headers=auth(p.token))).json()
    assert mine == [made]


async def test_not_me_only_on_own_lines_and_feeds_corrections(
    client, db, premiere_pair, ready_premiere
):
    p, date_id = premiere_pair, ready_premiere.params["date_id"]
    # The tester is side a: their agent speaks the even lines.
    assert (await react(client, date_id, p.token, 1, "not_me")).status_code == 422
    assert (await react(client, date_id, p.token, 1, "so_me")).status_code == 422
    assert (await react(client, date_id, p.token, 1, "laugh")).status_code == 201
    assert (await react(client, date_id, p.token, 99, "laugh")).status_code == 422
    assert (await react(client, date_id, p.token, 2, "score")).status_code == 422
    extra = await client.post(
        f"/premieres/{date_id}/reactions", headers=auth(p.token),
        json={"turn_idx": 2, "kind": "not_me", "note": "always ask for their number"},
    )
    assert extra.status_code == 422  # no free text
    assert await all_(db, "SELECT id FROM agent_corrections") == []

    assert (await react(client, date_id, p.token, 2, "not_me")).status_code == 201
    assert (await react(client, date_id, p.token, 4, "so_me")).status_code == 201
    assert await all_(db, "SELECT user_id, date_id, turn_idx, reason FROM agent_corrections") == [
        (p.tester, date_id, 2, "not_me")
    ]
    assert await all_(
        db, "SELECT payload, dedupe_key FROM jobs WHERE kind = 'style.notes'"
    ) == [({"user_id": p.tester}, f"style:{p.tester}")]


async def test_withheld_line_cannot_be_reacted_to(client, db, premiere_pair, ready_premiere):
    p, date_id = premiere_pair, ready_premiere.params["date_id"]
    # Turn 5's speaker was not shown line 4: it read as an injection.
    await db.execute(
        "UPDATE date_turns SET withheld_input = true WHERE date_id = %s AND idx = 5", (date_id,)
    )
    turns = (await client.post(f"/premieres/{date_id}/solo", headers=auth(p.token))).json()["turns"]
    assert turns[4]["text"] == WITHHELD
    assert (await react(client, date_id, p.token, 4, "not_me")).status_code == 422


# --- the recap ---


async def test_recap_after_the_first_finish_and_on_each_reaction(
    client, db, premiere_pair, ready_premiere
):
    p, date_id = premiere_pair, ready_premiere.params["date_id"]
    recap_url = f"/premieres/{date_id}/recap"
    await db.execute(
        "UPDATE date_turns SET flagged_invented = true WHERE date_id = %s AND idx = 11", (date_id,)
    )
    await react(client, date_id, p.token, 7, "laugh")
    for kind in ("laugh", "love", "cringe"):  # a flagged line is never a moment
        await react(client, date_id, p.token, 11, kind)
    assert (await client.get(recap_url, headers=auth(p.token))).status_code == 409
    assert await all_(db, "SELECT date_id FROM recaps") == []

    finished = await client.post(f"/premieres/{date_id}/finished", headers=auth(p.token))
    assert finished.status_code == 200
    assert finished.json() == {
        "moments": [
            {"turn_idx": 7, "speaker_name": "Ravi", "text": "Line 7", "reactions": {"laugh": 1}},
            {"turn_idx": 2, "speaker_name": "Tess", "text": "Line 2", "reactions": {}},
            {"turn_idx": 5, "speaker_name": "Ravi", "text": "Line 5", "reactions": {}},
        ],
        "ask_in_person": ASK,
    }

    # Ravi's reactions, later, move his moment up for both of them.
    await react(client, date_id, p.other_token, 9, "love")
    await react(client, date_id, p.other_token, 9, "laugh")
    recap = (await client.get(recap_url, headers=auth(p.token))).json()
    assert [m["turn_idx"] for m in recap["moments"]] == [9, 7, 2]
    assert recap["moments"][0]["reactions"] == {"love": 1, "laugh": 1}


async def test_the_recap_is_masked_at_read_time(client, db, premiere_pair, ready_premiere):
    """C9: the stored recap is checked again against both people's never-share lists as
    they are now: a moment that leaks one is left out, a question that does is null."""
    p, date_id = premiere_pair, ready_premiere.params["date_id"]
    recap_url = f"/premieres/{date_id}/recap"
    await react(client, date_id, p.token, 7, "laugh")
    await client.post(f"/premieres/{date_id}/finished", headers=auth(p.token))
    await db.execute(
        "UPDATE recaps SET ask_in_person = 'Ask about Quillmark' WHERE date_id = %s", (date_id,)
    )
    await db.execute(
        "INSERT INTO never_share (user_id, value, kind) VALUES (%s, 'Line 7', 'manual'), "
        "(%s, 'Quillmark Analytics', 'org')",
        (p.other, p.tester),
    )

    for token in (p.token, p.other_token):
        recap = (await client.get(recap_url, headers=auth(token))).json()
        assert [m["turn_idx"] for m in recap["moments"]] == [2, 5]
        assert recap["ask_in_person"] is None
    # The other's finish returns the recap masked the same way.
    finished = await client.post(f"/premieres/{date_id}/finished", headers=auth(p.other_token))
    assert 7 not in [m["turn_idx"] for m in finished.json()["moments"]]
    assert "Line 7" not in finished.text


async def test_the_recap_shows_reactions_only_to_who_has_finished(
    client, db, premiere_pair, ready_premiere
):
    """Contract 2 (final review D-I1): until the caller has watched to the end, every
    moment comes with `reactions: {}`, so the other side's reactions cannot spoil it. Nor
    can the order: the moments come in line order, not by reaction count. The text and the
    question are the same for both."""
    p, date_id = premiere_pair, ready_premiere.params["date_id"]
    recap_url = f"/premieres/{date_id}/recap"
    await react(client, date_id, p.token, 7, "laugh")
    tess = (await client.post(f"/premieres/{date_id}/finished", headers=auth(p.token))).json()
    assert tess["moments"][0]["reactions"] == {"laugh": 1}
    assert [m["turn_idx"] for m in tess["moments"]] == [7, 2, 5]  # the most reacted first

    ravi = (await client.get(recap_url, headers=auth(p.other_token))).json()
    assert ravi == {
        "moments": sorted(
            ({**m, "reactions": {}} for m in tess["moments"]), key=lambda m: m["turn_idx"]
        ),
        "ask_in_person": ASK,
    }
    assert [m["turn_idx"] for m in ravi["moments"]] == [2, 5, 7]
    assert (await client.get(recap_url, headers=auth(p.token))).json() == tess

    finished = await client.post(f"/premieres/{date_id}/finished", headers=auth(p.other_token))
    assert finished.json() == tess
    assert (await client.get(recap_url, headers=auth(p.other_token))).json() == tess
    assert await all_(
        db, "SELECT user_id FROM premiere_finishes WHERE date_id = %s ORDER BY finished_at",
        (date_id,),
    ) == [(p.tester,), (p.other,)]
    # Finishing again changes nothing.
    again = await client.post(f"/premieres/{date_id}/finished", headers=auth(p.token))
    assert again.json() == tess
    assert len(await all_(db, "SELECT 1 FROM premiere_finishes")) == 2


async def test_premiere_turns_say_which_are_withheld(client, db, premiere_pair, ready_premiere):
    """Contract 3: the phone hides the reaction bar on a withheld line."""
    p, date_id = premiere_pair, ready_premiere.params["date_id"]
    await db.execute(
        "UPDATE date_turns SET withheld_input = true WHERE date_id = %s AND idx = 4", (date_id,)
    )
    solo = (await client.post(f"/premieres/{date_id}/solo", headers=auth(p.token))).json()
    assert [t["withheld"] for t in solo["turns"]] == [t["idx"] == 3 for t in solo["turns"]]
    assert (await react(client, date_id, p.token, 3, "love")).status_code == 422


# --- a closed chat or a stopped premiere ---


async def test_gone_premiere_410(client, db, premiere_pair):
    p = premiere_pair
    date_id = await insert_premiere(db, p.tester, p.other, chat_status="closed")
    session_id = await insert_session(db, date_id, p.tester, "inviting")
    me = auth(p.token)
    calls = [
        client.get(f"/premieres/{date_id}", headers=me),
        client.post(f"/premieres/{date_id}/together", headers=me),
        client.post(f"/premieres/{date_id}/solo", headers=me),
        react(client, date_id, p.token, 0, "laugh"),
        client.get(f"/premieres/{date_id}/stream", headers=me),
        client.post(f"/premieres/sessions/{session_id}/join", headers=auth(p.other_token)),
        # Its lines, through the date routes, too.
        client.get(f"/dates/{date_id}/turns", headers=me),
        client.get(f"/dates/{date_id}/stream", headers=me),
    ]
    for call in calls:
        assert (await call).status_code == 410
    assert await all_(db, "SELECT id FROM reactions") == []


async def test_failed_premiere_lines_410(client, db, premiere_pair):
    p = premiere_pair
    date_id = await insert_premiere(db, p.tester, p.other, status="failed", reviewed=False)
    me = auth(p.token)
    for url in (f"/premieres/{date_id}", f"/dates/{date_id}/turns", f"/dates/{date_id}/stream"):
        assert (await client.get(url, headers=me)).status_code == 410


async def test_strangers_and_other_dates_get_404(
    client, db, premiere_pair, ready_premiere, make_users
):
    [stranger] = await make_users(1)
    date_id = ready_premiere.params["date_id"]
    stranger_token = await session_for(db, stranger)
    response = await client.get(f"/premieres/{date_id}", headers=auth(stranger_token))
    assert response.status_code == 404
    # A practice date of the tester's is no premiere.
    [(practice,)] = await all_(
        db,
        "INSERT INTO dates (kind, user_a, user_b, scenario_id, spec, status) "
        "SELECT 'practice', user_a, user_b, 'first_hello', spec, 'done' FROM dates "
        "WHERE id = %s RETURNING id",
        (date_id,),
    )
    me = auth(premiere_pair.token)
    assert (await client.get(f"/premieres/{practice}", headers=me)).status_code == 404


async def test_stream_events_are_unnamed_until_done(client, watched_premiere):
    events = parse_sse(
        (
            await client.get(
                f"/premieres/{watched_premiere.params['date_id']}/stream",
                headers=auth(watched_premiere.token),
            )
        ).text
    )
    assert [e.get("event") for e in events] == [None, "done"]
    assert events[0]["data"]["session"]["status"] == "done"
    assert events[1]["data"] == {"you": "a", "status": "done"}
