"""GET /drop, POST /drop/{item_id}, GET /likes-you and POST /likes-you/{user_id}."""

from datetime import date, timedelta

import pytest
from psycopg.types.json import Jsonb

from date_fixtures import auth
from drops_helpers import (
    activity,
    at,
    insert_date,
    insert_drop,
    insert_item,
    insert_trailer,
    item,
    open_chat,
    set_intent,
)
from helpers import all_
from pebblin_api.privacy import assert_no_private
from pebblin_core import drops
from pebblin_core.jobs import Priority, enqueue
from pebblin_core.guards.pii import PiiSpan
from pebblin_core.persona.store import add_never_share, set_field
from pebblin_core.photos.store import photo_url, save_photo

NOBODY = "No one nearby yet. Try widening your distance."
DONE = "That's today's drop. Next one at 9 pm."
LABEL = "AI-generated from your agents' date"


async def get_drop(client, token) -> dict:
    response = await client.get("/drop", headers=auth(token))
    assert response.status_code == 200
    body = response.json()
    assert_no_private(body)
    return body


async def give_profile(db, app, user_id: int) -> str:
    """Prompts (one holding a never-share value), two accepted tags and a profile photo.
    Returns the photo's url."""
    await set_field(db, user_id, "prompts", [
        {"prompt_id": "perfect_sunday", "answer": "Chai on the terrace, then cricket."},
        {"prompt_id": "green_flag", "answer": "Ask me about Zenvault Labs."},
    ], "user")
    await add_never_share(db, user_id, [PiiSpan("Zenvault Labs", "org", 0, 13, True)])
    await db.execute(
        "INSERT INTO photo_tags (user_id, tag_id, status, source) VALUES "
        "(%s, 'cricket', 'accepted', 'manual'), (%s, 'cycling', 'rejected', 'photo')",
        (user_id, user_id),
    )
    path = save_photo(app.state.settings, b"RIFF-not-really-webp")
    await db.execute(
        "INSERT INTO profile_photos (user_id, path, position) VALUES (%s, %s, 0)", (user_id, path)
    )
    return photo_url(path)


async def test_drop_shows_trailer_and_plain_cards(client, app, db, token, drop_tester, man,
                                                  tmp_data_dir):
    ravi = await man("Ravi")
    photo = await give_profile(db, app, ravi)
    arun = await man("Arun", is_synthetic=True, avatar_seed="a1b2")
    kiran = await man("Kiran")
    plain = await insert_item(db, drop_tester, ravi)
    waiting_date = await insert_date(db, drop_tester, kiran, status="running")
    waiting = await insert_item(db, drop_tester, kiran, "preparing", date_id=waiting_date)
    await set_intent(db, drop_tester, kiran, "interested")
    d = await insert_date(db, drop_tester, arun)
    trailer_id = await insert_trailer(db, d)
    await set_intent(db, drop_tester, arun, "sent_agent")
    sent = await insert_item(db, drop_tester, arun, "trailer", date_id=d)  # newest: on top

    body = await get_drop(client, token)

    assert body["empty_reason"] is None and body["preparing_eta_min"] is None
    assert [i["item_id"] for i in body["items"]] == [sent, waiting, plain]
    top, middle, bottom = body["items"]
    assert top == {
        "item_id": sent,
        "kind": "trailer",
        "person": {
            "user_id": arun, "first_name": "Arun", "age": 29, "distance_band": "<2 km",
            "is_synthetic": True, "avatar_seed": "a1b2", "photo_url": None,
            "prompts": [], "interests": [],
        },
        "trailer": {
            "trailer_id": trailer_id,
            "date_id": d,
            "best_lines": [{"speaker_name": "Tess", "text": "Line 0"}],
            "why_click": "You both mentioned kites.",
            "worth_knowing": None,
            "icebreaker": "Did the kite ever come down?",
            "label": LABEL,
        },
        "like_label": "Interested",
        "trailer_ready": True,
        "agent_on_date": False,
    }
    assert (middle["kind"], middle["agent_on_date"], middle["like_label"]) == (
        "plain", True, "Like"
    )
    person = bottom["person"]
    # The answer naming a never-share value is left out whole.
    assert person["prompts"] == [
        {"question": "My perfect Sunday", "answer": "Chai on the terrace, then cricket."}
    ]
    assert person["interests"] == ["Cricket"]
    assert person["photo_url"] == photo and not person["is_synthetic"]
    assert (await client.get(photo, headers=auth(token))).status_code == 200


async def test_a_card_answer_may_say_its_owners_first_name(client, db, token, drop_tester, man):
    """A card's own first name is no leak, though it is a word of the owner's never-share
    full name (A31c); another word of that value still hides the answer."""
    ravi = await man("Ravi")
    await set_field(db, ravi, "prompts", [
        {"prompt_id": "perfect_sunday", "answer": "Ravi, chai lover, at your service."},
        {"prompt_id": "green_flag", "answer": "Ask me about the Mehra side of the family."},
    ], "user")
    await add_never_share(db, ravi, [PiiSpan("Ravi Mehra", "person", 0, 10, True)])
    await insert_item(db, drop_tester, ravi)

    [item] = (await get_drop(client, token))["items"]

    assert item["person"]["prompts"] == [
        {"question": "My perfect Sunday", "answer": "Ravi, chai lover, at your service."}
    ]


async def test_a_possessive_never_share_word_hides_the_answer(
    client, db, token, drop_tester, man
):
    """C2: "Zorvathi's" is the never-share surname, possessive; an everyday word of a
    never-share address ("park") is not withheld."""
    ravi = await man("Ravi")
    await set_field(db, ravi, "prompts", [
        {"prompt_id": "perfect_sunday", "answer": "Zorvathi's kitchen, every Sunday."},
        {"prompt_id": "green_flag", "answer": "Walking in the park."},
    ], "user")
    await add_never_share(db, ravi, [
        PiiSpan("Ravi Zorvathi", "person", 0, 13, True),
        PiiSpan("Flat 4, Hiranandani Park, Powai", "address", 0, 31, True),
    ])
    await insert_item(db, drop_tester, ravi)

    [item] = (await get_drop(client, token))["items"]

    assert item["person"]["prompts"] == [
        {"question": "A green flag I always notice", "answer": "Walking in the park."}
    ]


async def test_cards_not_to_show_are_hidden(client, db, token, drop_tester, man):
    await insert_drop(db, drop_tester, day=date.today() - timedelta(days=1))
    undelivered = await insert_drop(db, drop_tester, delivered=False)
    await insert_item(db, drop_tester, await man("Undelivered"), drop_id=undelivered)
    await insert_item(db, drop_tester, await man("Waiting"), "preparing")  # not liked yet
    blocker = await man("Blocker")
    await insert_item(db, drop_tester, blocker)
    await db.execute("INSERT INTO blocks VALUES (%s, %s)", (blocker, drop_tester))
    chatting = await man("Chatting")
    await insert_item(db, drop_tester, chatting)
    await open_chat(db, drop_tester, chatting)
    await insert_item(db, drop_tester, await man("Gone"), "acted")

    body = await get_drop(client, token)

    assert body["items"] == []
    assert body["empty_reason"] == DONE  # there are people left to suggest tomorrow


async def test_first_drop_eta_copy(client, db, token, drop_tester, man):
    """While the first drop is prepared, the app says "Your first drop is being prepared,
    about {n} min" with the server's n."""
    await enqueue(db, "drop.first", {"user_id": drop_tester}, Priority.DROP_PREP,
                  dedupe_key=f"first-drop:{drop_tester}")  # as confirming the card does
    body = await get_drop(client, token)
    assert (body["items"], body["empty_reason"], body["preparing_eta_min"]) == ([], None, 14)

    for name in ("Arun", "Bala"):
        await man(name, is_synthetic=True)
    await db.execute("DELETE FROM jobs WHERE kind = 'drop.first'")
    await drops.run_first_drop(db, {"user_id": drop_tester}, at(10, 0))
    body = await get_drop(client, token)
    # ceil((2 × 7 × 5.6 + 115 + 2 × 90) / 60) + 1
    assert (body["items"], body["empty_reason"], body["preparing_eta_min"]) == ([], None, 8)

    await db.execute("UPDATE dates SET status = 'failed'")  # both dates fail: no trailers
    await drops.tick_deliver(db, drops.Settings(_env_file=None), at(10, 5))
    body = await get_drop(client, token)
    assert body["preparing_eta_min"] is None
    assert [i["kind"] for i in body["items"]] == ["plain", "plain"]


async def test_empty_reasons_exact(client, db, token, drop_tester, man):
    await insert_drop(db, drop_tester, day=date.today() - timedelta(days=1))
    body = await get_drop(client, token)
    assert body == {"items": [], "empty_reason": NOBODY, "preparing_eta_min": None}

    someone = await man("Someone")
    body = await get_drop(client, token)
    assert body == {"items": [], "empty_reason": DONE, "preparing_eta_min": None}

    await set_intent(db, drop_tester, someone, "passed")  # suppressed for 30 days
    assert (await get_drop(client, token))["empty_reason"] == NOBODY


@pytest.mark.parametrize(
    ("mode", "plain_label"), [("scout", "Like"), ("ask", "Send my agent"), ("off", "Like")]
)
async def test_like_label_by_mode(client, db, token, drop_tester, man, mode, plain_label):
    await db.execute("UPDATE users SET ai_mode = %s WHERE id = %s", (mode, drop_tester))
    await insert_item(db, drop_tester, await man("Plain"))
    arun = await man("Arun", is_synthetic=True)
    d = await insert_date(db, drop_tester, arun)
    await insert_trailer(db, d)
    await insert_item(db, drop_tester, arun, "trailer", date_id=d)
    keen = await man("Keen")
    await set_intent(db, keen, drop_tester, "interested")

    labels = {i["kind"]: i["like_label"] for i in (await get_drop(client, token))["items"]}
    assert labels == {"trailer": "Interested", "plain": plain_label}
    likes = (await client.get("/likes-you", headers=auth(token))).json()
    assert [card["like_label"] for card in likes["items"]] == [plain_label]


async def test_ask_user_and_off_user_meet_by_mutual_like(client, db, token, drop_tester, man):
    """No date can ever run with an Off user, so the Ask-me-first tester's button says
    "Like", and their Like is interest: with the Off user's own like, the chat opens."""
    await db.execute("UPDATE users SET ai_mode = 'ask' WHERE id = %s", (drop_tester,))
    omar = await man("Omar", ai_mode="off")
    card = await insert_item(db, drop_tester, omar)
    keen = await man("Kunal", ai_mode="off")
    await set_intent(db, keen, drop_tester, "interested")
    await set_intent(db, omar, drop_tester, "interested")
    headers = auth(token)

    [shown] = (await get_drop(client, token))["items"]
    assert shown["like_label"] == "Like"
    likes = (await client.get("/likes-you", headers=headers)).json()["items"]
    assert [card["like_label"] for card in likes] == ["Like"]  # Kunal; Omar is in the list

    response = await client.post(f"/drop/{card}", json={"action": "like"}, headers=headers)

    body = response.json()
    assert body["status"] == "acted" and body["chat_id"] is not None
    assert await all_(db, "SELECT intent FROM pair_intents WHERE actor_id = %s AND "
                      "target_id = %s", (drop_tester, omar)) == [("interested",)]
    assert await all_(db, "SELECT count(*) FROM dates") == [(0,)]


async def trailer_job(db, date_id: int, status: str) -> None:
    await db.execute(
        "INSERT INTO jobs (kind, payload, priority, status) VALUES ('trailer.write', %s, %s, %s)",
        (Jsonb({"date_id": date_id}), Priority.TRAILER, status),
    )


async def intent_of(db, actor: int, target: int) -> str:
    [(intent,)] = await all_(
        db, "SELECT intent FROM pair_intents WHERE actor_id = %s AND target_id = %s",
        (actor, target),
    )
    return intent


@pytest.fixture
async def like_card(client, token):
    """Like the tester's only card, and return (the button it showed, the answer)."""

    async def like() -> tuple[str, dict]:
        [card] = (await get_drop(client, token))["items"]
        response = await client.post(
            f"/drop/{card['item_id']}", json={"action": "like"}, headers=auth(token)
        )
        assert response.status_code == 200
        return card["like_label"], response.json()

    return like


# "done": the editor found no line to quote. "dead": its job died.
no_trailer = pytest.mark.parametrize("job", ["done", "dead"])


@no_trailer
async def test_an_ask_like_after_a_date_without_a_trailer_is_interest(
    db, drop_tester, man, like_card, job
):
    """The pair had its one date and no trailer is coming, so there is no agent to send: the
    Like could only be "sent_agent" again, and never led to a chat."""
    await db.execute("UPDATE users SET ai_mode = 'ask' WHERE id = %s", (drop_tester,))
    ravi = await man("Ravi")
    d = await insert_date(db, drop_tester, ravi)
    await trailer_job(db, d, job)
    card = await insert_item(db, drop_tester, ravi, date_id=d)
    await set_intent(db, drop_tester, ravi, "sent_agent")

    assert await like_card() == ("Like", {"item_id": card, "status": "plain", "chat_id": None})

    assert await intent_of(db, drop_tester, ravi) == "interested"
    assert ("liked_you", {"user_id": drop_tester}) in await activity(db, ravi)
    assert await all_(db, "SELECT id FROM dates") == [(d,)]  # no second date


@no_trailer
async def test_two_ask_users_whose_date_has_no_trailer_meet_by_mutual_like(
    app, db, drop_tester, man, like_card, job
):
    await db.execute("UPDATE users SET ai_mode = 'ask' WHERE id = %s", (drop_tester,))
    ravi = await man("Ravi", ai_mode="ask")
    d = await insert_date(db, ravi, drop_tester)  # either may be the date's A
    await trailer_job(db, d, job)
    await insert_item(db, drop_tester, ravi, date_id=d)
    his = await insert_item(db, ravi, drop_tester, date_id=d)
    await set_intent(db, drop_tester, ravi, "sent_agent")
    await set_intent(db, ravi, drop_tester, "sent_agent")

    label, body = await like_card()
    assert (label, body["chat_id"]) == ("Like", None)  # his agent is not his own yes
    acted = await drops.act_on_item(db, ravi, his, "like", app.state.settings)

    assert acted.status == "acted" and acted.chat_id is not None


@no_trailer
async def test_an_ask_like_without_a_trailer_opens_the_chat_with_someone_interested(
    client, db, token, drop_tester, man, like_card, job
):
    await db.execute("UPDATE users SET ai_mode = 'ask' WHERE id = %s", (drop_tester,))
    ravi, kunal = await man("Ravi"), await man("Kunal")
    for them in (ravi, kunal):
        await trailer_job(db, await insert_date(db, drop_tester, them), job)
        await set_intent(db, them, drop_tester, "interested")
    await insert_item(db, drop_tester, ravi)
    await set_intent(db, drop_tester, ravi, "sent_agent")
    likes = (await client.get("/likes-you", headers=auth(token))).json()["items"]
    assert [card["like_label"] for card in likes] == ["Like"]  # Kunal's

    label, body = await like_card()

    assert label == "Like"
    assert body["status"] == "acted" and body["chat_id"] is not None


@no_trailer
@pytest.mark.parametrize("closed", [False, True], ids=["batch-open", "batch-closed"])
async def test_an_ask_like_as_interest_never_meets_a_late_trailer(
    app, db, drop_tester, man, like_card, job, closed
):
    """Ravi's next drop picked the tester again. Closing it queued the trailer once more, so a
    Like given as interest met a trailer its giver never answered."""
    settings = app.state.settings
    await db.execute("UPDATE users SET ai_mode = 'ask' WHERE id = %s", (drop_tester,))
    ravi, other = await man("Ravi"), await man("Other")
    d = await insert_date(db, drop_tester, ravi)
    await trailer_job(db, d, job)
    await set_intent(db, drop_tester, ravi, "sent_agent")
    drop = await insert_drop(db, ravi, prepared=False, delivered=False)
    his = await insert_item(db, ravi, drop_tester, drop_id=drop, date_id=d)
    await insert_item(db, drop_tester, ravi, date_id=d)
    running = await insert_date(db, ravi, other, status="running")  # keeps the batch open
    await insert_item(db, ravi, other, "preparing", drop_id=drop, date_id=running)

    async def close() -> None:
        await db.execute("UPDATE dates SET status = 'failed' WHERE id = %s", (running,))
        assert await drops.close_batch_if_done(db, drop, at(20))
        await drops.deliver(db, drop, at(21))

    if closed:
        await close()
    label, body = await like_card()
    if not closed:
        await close()

    assert (label, body["status"], body["chat_id"]) == ("Like", "plain", None)
    assert await intent_of(db, drop_tester, ravi) == "interested"
    assert await all_(db, "SELECT status FROM jobs WHERE kind = 'trailer.write'") == [(job,)]
    assert await item(db, his) == ("plain", d)
    acted = await drops.act_on_item(db, ravi, his, "like", settings)
    assert acted.chat_id is not None


@pytest.mark.parametrize(
    ("status", "job"),
    [("running", None), ("done", None), ("done", "queued"), ("done", "running"),
     ("aborted", "done")],
)
async def test_an_ask_like_still_sends_the_agent_while_a_trailer_may_come(
    db, drop_tester, man, like_card, status, job
):
    """Interest is never recorded for an Ask-me-first user who only sent their agent. That
    holds for another pair's date without a trailer, too."""
    await db.execute("UPDATE users SET ai_mode = 'ask' WHERE id = %s", (drop_tester,))
    ravi, other = await man("Ravi"), await man("Other")
    d = await insert_date(db, drop_tester, ravi, status=status)
    if job:
        await trailer_job(db, d, job)
    await trailer_job(db, await insert_date(db, drop_tester, other), "dead")
    await trailer_job(db, await insert_date(db, ravi, other), "dead")
    await insert_item(db, drop_tester, ravi, date_id=d)
    await set_intent(db, ravi, drop_tester, "interested")

    label, body = await like_card()

    assert (label, body["chat_id"]) == ("Send my agent", None)
    assert await intent_of(db, drop_tester, ravi) == "sent_agent"


async def test_like_on_a_plain_card_starts_a_date(client, db, token, drop_tester, man):
    arun = await man("Arun", is_synthetic=True)
    card = await insert_item(db, drop_tester, arun)
    headers = auth(token)

    wrong = await client.post(f"/drop/{card}", json={"action": "interested"}, headers=headers)
    assert wrong.status_code == 409
    bad = await client.post(f"/drop/{card}", json={"action": "love"}, headers=headers)
    assert bad.status_code == 422
    response = await client.post(f"/drop/{card}", json={"action": "like"}, headers=headers)

    assert response.status_code == 200
    assert response.json() == {"item_id": card, "status": "preparing", "chat_id": None}
    status, date_id = await item(db, card)
    assert status == "preparing"
    assert await all_(db, "SELECT kind, status FROM dates WHERE id = %s", (date_id,)) == [
        ("short", "queued")
    ]
    [shown] = (await get_drop(client, token))["items"]
    assert (shown["kind"], shown["agent_on_date"]) == ("plain", True)
    # The persona answers the like in its own time.
    [(payload,)] = await all_(db, "SELECT payload FROM jobs WHERE kind = 'synthetic.decide'")
    assert payload == {"persona": arun, "other": drop_tester}
    missing = await client.post("/drop/999999", json={"action": "pass"}, headers=headers)
    assert missing.status_code == 404


async def test_interested_opens_the_chat(client, db, token, drop_tester, man):
    ravi = await man("Ravi")
    d = await insert_date(db, drop_tester, ravi)
    await insert_trailer(db, d)
    card = await insert_item(db, drop_tester, ravi, "trailer", date_id=d)
    await set_intent(db, ravi, drop_tester, "interested")

    response = await client.post(f"/drop/{card}", json={"action": "interested"},
                                 headers=auth(token))

    body = response.json()
    assert body["status"] == "acted" and body["chat_id"] is not None
    [(kind, payload)] = await activity(db, drop_tester)
    assert (kind, payload) == ("chat_opened", {"chat_id": body["chat_id"]})


async def test_likes_you_shape_and_photo(client, app, db, token, drop_tester, man, tmp_data_dir):
    ravi = await man("Ravi")
    photo = await give_profile(db, app, ravi)
    await set_intent(db, ravi, drop_tester, "sent_agent")

    response = await client.get("/likes-you", headers=auth(token))

    body = response.json()
    assert list(body) == ["items"]
    [card] = body["items"]
    assert card["like_label"] == "Like"
    assert card["person"]["user_id"] == ravi and card["person"]["photo_url"] == photo
    assert card["person"]["interests"] == ["Cricket"]
    assert (await client.get(photo, headers=auth(token))).status_code == 200

    await db.execute("INSERT INTO blocks VALUES (%s, %s)", (drop_tester, ravi))
    assert (await client.get("/likes-you", headers=auth(token))).json() == {"items": []}
    assert (await client.get(photo, headers=auth(token))).status_code == 404


async def test_acting_on_likes_you(client, db, token, drop_tester, man):
    ravi = await man("Ravi")
    await set_intent(db, ravi, drop_tester, "interested")
    headers = auth(token)

    response = await client.post(f"/likes-you/{ravi}", json={"action": "like"}, headers=headers)

    body = response.json()
    assert response.status_code == 200
    assert body["status"] == "acted" and body["chat_id"] is not None
    assert (await client.get("/likes-you", headers=headers)).json() == {"items": []}


async def test_likes_you_takes_only_like_or_pass(client, db, token, drop_tester, man):
    """Final review C minor: the card offers Like and Pass, nothing else."""
    ravi = await man("Ravi")
    await set_intent(db, ravi, drop_tester, "interested")
    response = await client.post(
        f"/likes-you/{ravi}", json={"action": "interested"}, headers=auth(token)
    )
    assert response.status_code == 422
    assert await all_(db, "SELECT count(*) FROM pair_intents WHERE actor_id = %s",
                      (drop_tester,)) == [(0,)]


async def test_likes_you_acts_only_on_a_card_the_user_can_see(
    client, db, token, drop_tester, man
):
    """Final review C minor: an open card the user has not been shown yet (its drop not
    delivered) is not acted on from "Likes you"; once shown, it is."""
    ravi = await man("Ravi")
    await set_intent(db, ravi, drop_tester, "interested")
    drop_id = await insert_drop(db, drop_tester, delivered=False)
    item_id = await insert_item(db, drop_tester, ravi, "plain", drop_id=drop_id)
    headers = auth(token)

    response = await client.post(f"/likes-you/{ravi}", json={"action": "like"}, headers=headers)
    assert response.status_code == 404
    assert (await item(db, item_id))[0] == "plain"

    await db.execute("UPDATE drops SET delivered_at = now() WHERE id = %s", (drop_id,))
    response = await client.post(f"/likes-you/{ravi}", json={"action": "like"}, headers=headers)
    assert response.status_code == 200
    assert response.json()["item_id"] == item_id


async def test_likes_you_refuses_who_has_not_liked(client, db, token, drop_tester, man):
    stranger, blocked = await man("Stan"), await man("Bharat")
    await set_intent(db, blocked, drop_tester, "interested")
    await db.execute("INSERT INTO blocks VALUES (%s, %s)", (blocked, drop_tester))
    headers = auth(token)
    for user_id in (stranger, blocked, drop_tester, 999999):
        response = await client.post(f"/likes-you/{user_id}", json={"action": "pass"},
                                     headers=headers)
        assert response.status_code == 404
    assert await all_(db, "SELECT count(*) FROM pair_intents WHERE actor_id = %s",
                      (drop_tester,)) == [(0,)]
