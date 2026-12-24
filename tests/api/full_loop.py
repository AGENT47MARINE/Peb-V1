"""`full_loop_client`: a whole PEBBLIN loop, seeded through the API and the worker with a
FakeLLM, for the no-private walk (spec 10.9, plan A2). Imported by `conftest.py`.

Two real testers, Tess and Ravi, sign up and onboard through the API, each with a practice
date against an AI persona. Ravi's first drop brings him a persona; Tess's brings Ravi and
the persona Kabir, each as a trailer card. Tess is interested in both: Kabir answers through
`synthetic.decide`, and Ravi through his own mirror card, so two chats open and two
premieres are made and reviewed. Messages go both ways, and Kabir replies. Tess watches the
Ravi premiere on her own with reactions, finishes it (the recap), then invites Ravi to
watch together and he joins and reacts; Kabir joins Tess's invite at once. Last, the persona
Arun likes Tess, so she has someone in "Likes you".

Every response the client receives during seeding passes `assert_no_private` (the client's
event hook), so the POST routes the loop uses are checked as well.
"""

import random
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime

import pytest

from date_fixtures import auth, session_for
from drops_helpers import make_person
from helpers import TEST_DSN, all_, save_fresh_card
from pebblin_core import drops
from pebblin_core.config import Settings
from pebblin_core.dates.editor import ReviewDraft, TrailerDraft
from pebblin_core.dates.editor_models import InventedFact, Quote, Signals
from pebblin_core.dates.engine import TurnGuards, TurnOutput
from pebblin_core.guards.output import OutputChecker
from pebblin_core.guards.pii import PiiSpan, RegexPiiDetector
from pebblin_core.llm.fake import Call, FakeLLM
from pebblin_core.matching.intents import act
from pebblin_core.persona.store import add_never_share, set_field
from pebblin_core.persona.style_notes import StyleNotes
from photo_fixtures import upload
from pebblin_worker import handlers
from pebblin_worker.handlers import CpuModels, Deps
from pebblin_worker.main import run_once

PRIVATE_MARKERS = ("PRIVATE-THOUGHT", "private thought")
"""Inner thoughts the fake agent writes. No response may carry them, under any key."""

_NOUNS = (
    "tea rain trains cricket hiking novels jazz biryani monsoon kites chess museums samosas "
    "gardens ferries poetry mangoes cycling sunsets podcasts"
).split()
_SIGNALS = Signals(reciprocity=4, shared_ground=3, humour_fit=4, friction_handled=2)
_TRANSCRIPT_LINE = re.compile(r"^(\d+) ([AB]): (.+)$", re.MULTILINE)
_SHORTLIST = ["cricket", "chai", "cycling", "board_games"]


class LoopLLM(FakeLLM):
    """A FakeLLM that answers by schema, so the loop needs no script of exact calls. Every
    turn carries a private inner thought and a non-zero interest delta, so a leak would show."""

    def __init__(self) -> None:
        super().__init__([])
        self.turns = 0

    async def generate_json(self, role, messages, schema, *, images=None):
        self.calls.append(Call(role, list(messages), schema, images))
        return self._answer(schema, messages)

    async def generate_text(self, role, messages):
        self.calls.append(Call(role, list(messages), None, None))
        return "Warm, quick to laugh, a little dry."

    def _answer(self, schema, messages):
        if schema is TurnOutput:
            i = self.turns
            self.turns += 1
            return TurnOutput(
                inner_thought=f"PRIVATE-THOUGHT-{i}",
                response=f"Honestly, {_NOUNS[i % 20]} beats {_NOUNS[(i * 7 + 3) % 20]} any day.",
                interest_delta=1 if i % 3 else 2,
                wants_to_end=True,  # each kind of date stops at its minimum
            )
        if schema.__name__ == "ReplyOutput":
            return schema(response=f"Ha, {_NOUNS[self.turns % 20]} is a strong choice.")
        if schema is TrailerDraft:
            lines = _TRANSCRIPT_LINE.findall(messages[-1]["content"])
            quotes = [
                Quote(turn=int(turn), speaker=who.lower(), text=text)
                for turn, who, text in lines[:2]
            ]
            return TrailerDraft(
                flags=[],
                best_lines=quotes,
                why_click="Both of you brought up chai.",
                worth_knowing=None,
                icebreaker="So, tea or trains?",
                signals=_SIGNALS,
            )
        if schema is ReviewDraft:
            return ReviewDraft(
                flags=[InventedFact(turn=3, speaker="b", claim="owns a boat")],
                default_moments=[1, 2, 4],
                ask_in_person="Mountains or the sea?",
                signals=_SIGNALS,
            )
        if schema is StyleNotes:
            return StyleNotes(notes=["Keeps it short and dry"])
        if schema.__name__ == "PhotoTags":
            return schema(tag_ids=[_SHORTLIST[0]], caption="A cricket bat against a wall")
        raise AssertionError(f"LoopLLM has no answer for {schema.__name__}")


class FakeEmbedder:
    def embed(self, texts: list[str]) -> list[list[float]]:
        return [[1.0] + [0.0] * 1023 for _ in texts]


class NoRisk:
    def score(self, text: str) -> float:
        return 0.0


class FakeShortlister:
    def is_person(self, img: bytes) -> bool:
        return False

    def shortlist(self, img: bytes, k: int = 25) -> list[str]:
        return _SHORTLIST


class NotNsfw:
    def is_nsfw(self, img: bytes) -> bool:
        return False


class AlwaysYes(random.Random):
    """An AI persona's roll that always comes up interested."""

    def random(self) -> float:
        return 0.0


@dataclass
class FullLoop:
    app: object
    client: object
    live_url: str
    db: object
    callers: dict[str, str]
    """Who walks the routes: name to session token."""
    params: dict[str, list] = field(default_factory=dict)
    """Values for each path parameter, from what the loop made."""
    ids: dict[str, int] = field(default_factory=dict)

    async def check_seeded(self) -> None:
        """The loop made every kind of thing the walk must read."""
        db = self.db
        expected = {
            "practice dates done": "SELECT count(*) FROM dates WHERE kind = 'practice' "
            "AND status = 'done'",
            "short dates with trailers": "SELECT count(*) FROM trailers",
            "premieres reviewed": "SELECT count(*) FROM premiere_reviews",
            "drops delivered": "SELECT count(*) FROM drops WHERE delivered_at IS NOT NULL",
            "open chats": "SELECT count(*) FROM chats WHERE status = 'open'",
            "persona replies": "SELECT count(*) FROM messages WHERE is_ai",
            "tester messages": "SELECT count(*) FROM messages WHERE NOT is_ai",
            "reactions": "SELECT count(*) FROM reactions",
            "recaps": "SELECT count(*) FROM recaps",
            # Solo viewing keeps no session: its reactions and the recap show it happened.
            "watch together sessions": "SELECT count(*) FROM premiere_sessions",
            "style notes": "SELECT count(*) FROM persona_fields WHERE path = 'style_notes'",
            "photo tags": "SELECT count(*) FROM photo_tags",
        }
        minimum = {"practice dates done": 2, "short dates with trailers": 3,
                   "premieres reviewed": 2, "drops delivered": 2, "open chats": 2,
                   "watch together sessions": 2}
        for what, query in expected.items():
            [(n,)] = await all_(db, query)
            assert n >= minimum.get(what, 1), f"the loop made too few {what}: {n}"
        kinds = {k for (k,) in await all_(db, "SELECT DISTINCT kind FROM activity")}
        for kind in ("chat_opened", "drop_ready", "message", "premiere_ready", "tags_ready",
                     "liked_you", "watch_invite"):
            assert kind in kinds, f"no {kind} activity: {sorted(kinds)}"


async def _ok(response, status: int = 200):
    assert response.status_code == status, f"{response.request.url}: {response.status_code} " \
        f"{response.text[:300]}"
    return response.json() if response.content else None


class _Seeder:
    def __init__(self, client, pool, db, make_users):
        self.client, self.pool, self.db, self.make_users = client, pool, db, make_users
        self.settings = Settings(_env_file=None)
        # The drop ticks run at a fixed time: noon today on the laptop's clock, before
        # `drop_hour - drop_prep_hours`. From then on `tick_prepare` would queue a second
        # drop for everyone and `tick_deliver` would deliver it, so a run in the evening
        # would seed a different loop from a run in the morning.
        self.tick_now = drops.local(datetime.now(UTC)).replace(
            hour=12, minute=0, second=0, microsecond=0)
        assert self.tick_now.hour < self.settings.drop_hour - self.settings.drop_prep_hours
        turn_guards = TurnGuards(OutputChecker(RegexPiiDetector()), NoRisk(), NoRisk())
        self.deps = Deps(
            self.settings,
            llm=LoopLLM(),
            cpu_models=CpuModels(nsfw=NotNsfw(), shortlister=FakeShortlister()),
            embedder=FakeEmbedder(),
            turn_guards=turn_guards,
        )

    async def drain(self) -> None:
        """Run every job, in the order the worker would: when none is due, the one due
        soonest is brought forward, so a turn waiting on a card build waits behind it."""
        while True:
            if await run_once(self.pool, self.deps, "loop"):
                continue
            moved = await all_(
                self.db,
                "UPDATE jobs SET run_after = now() WHERE id = (SELECT id FROM jobs "
                "WHERE status = 'queued' ORDER BY run_after, priority, id LIMIT 1) RETURNING id",
            )
            if not moved:
                return

    async def work(self, *, ticks: bool = True) -> None:
        """Run every job; with `ticks`, also the drop ticks, until nothing is left."""
        for _ in range(4 if ticks else 1):
            await self.drain()
            if ticks:
                async with self.pool.connection() as conn:
                    for tick in drops.TICKS:
                        await tick(conn, self.settings, self.tick_now)
        await self.drain()

    async def persona(self, name: str, **columns) -> int:
        """An onboarded AI persona in Mumbai with a profile, fake never-share values and a
        fresh date card."""
        uid = await make_person(
            self.make_users, self.db, name, is_synthetic=True, watch_together=True,
            avatar_seed=f"{name.lower()}-seed", **columns,
        )
        await set_field(self.db, uid, "hot_takes", ["Filter coffee beats espresso"], "synthetic")
        await set_field(self.db, uid, "topics", {
            "work": {"on": True, "line": "I teach maths"},
            "family": {"on": False, "line": None},
            "past_relationships": {"on": False, "line": None},
        }, "synthetic")
        await set_field(
            self.db, uid, "dealbreakers",
            {"kids": "open", "smoking": "no", "intent": "long_term"}, "synthetic",
        )
        await add_never_share(self.db, uid, [
            PiiSpan(f"{name} Vornekar", "person", 0, 0, True),
            PiiSpan("Quillmark Analytics", "org", 0, 0, True),
        ])
        await save_fresh_card(self.db, uid)
        return uid

    async def signup(self, username: str) -> str:
        body = await _ok(
            await self.client.post("/auth/signup", json={"username": username, "pin": "2468"}),
            201,
        )
        return body["token"]

    async def onboard(
        self, token: str, name: str, gender: str, wants: str, lat: float, persona: int
    ) -> None:
        """Every onboarding step through the API, the practice date included."""
        c, h = self.client, auth(token)
        await _ok(await c.put("/me/consents", headers=h, json={
            "photo_analysis": True, "ai_mode": "scout", "watch_together": True,
        }))
        await _ok(await c.put("/me/basics", headers=h, json={
            "first_name": name, "birth_date": "1997-03-02", "gender": gender,
            "interested_in": [wants], "age_min": 20, "age_max": 40, "max_km": 50,
        }))
        await _ok(await c.put("/me/location", headers=h, json={"lat": lat, "lon": 72.8777}), 204)
        await _ok(await upload(c, token, "profile-photos"), 201)
        await _ok(await upload(c, token, "interest-photos"), 201)
        prompt_ids = [p["id"] for p in await _ok(await c.get("/prompts", headers=h))][:3]
        answers = ["Chai on the terrace, then cricket.", "I work at Infosys and I like it.",
                   "Someone who laughs at their own jokes."]
        saved = await _ok(await c.put("/me/prompts", headers=h, json=[
            {"prompt_id": i, "answer": a} for i, a in zip(prompt_ids, answers)
        ]))
        assert saved["removed_notice"], "the employer should have been cut out"
        pairs = [p["id"] for p in await _ok(await c.get("/quickfire", headers=h))][:15]
        await _ok(await c.put("/me/quickfire", headers=h, json=[
            {"pair_id": i, "choice": "left"} for i in pairs
        ]), 204)
        peeves = [p["id"] for p in await _ok(await c.get("/pet-peeves", headers=h))][:3]
        await _ok(await c.put("/me/pet-peeves", headers=h, json=peeves), 204)
        await _ok(await c.put("/me/hot-takes", headers=h, json=["Pineapple belongs on pizza"]))
        await _ok(await c.put("/me/dealbreakers", headers=h, json={
            "kids": "open", "smoking": "no", "intent": "long_term",
        }), 204)
        await _ok(await c.put("/me/share", headers=h, json={
            "work": {"on": True, "line": "I design apps"},
            "family": {"on": True, "line": None},
            "past_relationships": {"on": False, "line": None},
        }))
        await self.work(ticks=False)  # the interest photo is tagged
        tags = await _ok(await c.get("/me/tags", headers=h))
        await _ok(await c.patch(f"/me/tags/{tags[0]['id']}", headers=h,
                                json={"status": "accepted"}))
        await _ok(await c.post("/me/tags", headers=h, json={"tag_id": "chai"}), 201)

        offered = [p["id"] for p in await _ok(await c.get("/practice/personas", headers=h))]
        assert persona in offered
        practice = await _ok(await c.post("/practice", headers=h, json={"persona_id": persona}))
        await self.work(ticks=False)
        await _ok(await c.post(
            f"/practice/{practice['date_id']}/corrections", headers=h,
            json=[{"turn_idx": 0, "reason": "too_formal"}],
        ), 202)
        await _ok(await c.post("/me/date-card/build", headers=h, json={"provisional": False}), 202)
        await self.work(ticks=False)
        await _ok(await c.get("/me/date-card", headers=h))
        assert (await _ok(await c.get("/me/readiness", headers=h)))["ready"]
        await _ok(await c.post("/me/date-card/confirm", headers=h), 204)
        await self.work()  # vectors, then the first drop: its dates, trailers, delivery

    async def drop_item(self, token: str, target: int) -> int:
        body = await _ok(await self.client.get("/drop", headers=auth(token)))
        [item] = [i for i in body["items"] if i["person"]["user_id"] == target]
        assert item["kind"] == "trailer", item
        return item["item_id"]

    async def interested(self, token: str, target: int) -> dict:
        item_id = await self.drop_item(token, target)
        return await _ok(await self.client.post(
            f"/drop/{item_id}", headers=auth(token), json={"action": "interested"}
        ))

    async def chat_with(self, token: str, other: int) -> int:
        chats = await _ok(await self.client.get("/chats", headers=auth(token)))
        [chat] = [c for c in chats if c["other"]["id"] == other]
        return chat["chat_id"]


@pytest.fixture
async def full_loop_client(
    app, client, live_url, pool, db, token, tester_id, make_users, tmp_data_dir, nsfw_fake,
    monkeypatch,
) -> FullLoop:
    monkeypatch.setattr(handlers, "DECIDE_RNG", AlwaysYes())
    seed = _Seeder(client, pool, db, make_users)
    c = client
    tess, tess_token = tester_id, token
    kabir = await seed.persona("Kabir")
    meera = await seed.persona("Meera", gender="woman", interested_in=("man",))

    ravi_token = await seed.signup("ravi")
    [(ravi,)] = await all_(db, "SELECT id FROM users WHERE username = 'ravi'")
    await seed.onboard(ravi_token, "Ravi", "man", "woman", 19.0850, meera)  # 1 km north
    await seed.onboard(tess_token, "Tess", "woman", "man", 19.0760, kabir)

    # Tess is interested in both trailers. Kabir answers through `synthetic.decide`; Ravi on
    # the mirror card Tess's first drop put in his list.
    await seed.interested(tess_token, kabir)
    await seed.interested(tess_token, ravi)
    opened = await seed.interested(ravi_token, tess)
    assert opened["chat_id"], opened
    await seed.work(ticks=False)  # Kabir decides; both premieres run and are reviewed
    ravi_chat = await seed.chat_with(tess_token, ravi)
    kabir_chat = await seed.chat_with(tess_token, kabir)

    for sender, chat_id, body in [
        (tess_token, ravi_chat, "Hi Ravi! Tea or trains?"),
        (ravi_token, ravi_chat, "Trains, obviously. Hi Tess!"),
        (tess_token, kabir_chat, "Hey Kabir, what are you reading?"),
    ]:
        await _ok(await c.post(f"/chats/{chat_id}/messages", headers=auth(sender),
                               json={"body": body}), 201)
    await seed.work(ticks=False)  # Kabir replies

    [(ravi_premiere,)] = await all_(db, "SELECT id FROM dates WHERE chat_id = %s", (ravi_chat,))
    [(kabir_premiere,)] = await all_(db, "SELECT id FROM dates WHERE chat_id = %s", (kabir_chat,))
    tess_h, ravi_h = auth(tess_token), auth(ravi_token)
    solo = await _ok(await c.post(f"/premieres/{ravi_premiere}/solo", headers=tess_h))
    own = next(t for t in solo["turns"] if t["speaker"] == t["you"] and not t["flagged"])
    for turn_idx, kind in [(own["idx"], "so_me"), (1, "laugh"), (2, "love")]:
        await _ok(await c.post(f"/premieres/{ravi_premiere}/reactions", headers=tess_h,
                               json={"turn_idx": turn_idx, "kind": kind}), 201)
    await _ok(await c.post(f"/premieres/{ravi_premiere}/finished", headers=tess_h))
    session = await _ok(await c.post(f"/premieres/{ravi_premiere}/together", headers=tess_h))
    await _ok(await c.post(f"/premieres/sessions/{session['id']}/join", headers=ravi_h))
    await _ok(await c.post(f"/premieres/{ravi_premiere}/reactions", headers=ravi_h,
                           json={"turn_idx": 4, "kind": "cringe"}), 201)
    await _ok(await c.post(f"/premieres/{kabir_premiere}/together", headers=tess_h))

    # Someone in Tess's "Likes you": a persona made after her drop, so not in her list.
    arun = await seed.persona("Arun")
    async with pool.connection() as conn:
        await act(conn, arun, tess, "interested", settings=seed.settings)

    dates = await all_(db, "SELECT id FROM dates ORDER BY id")
    keys = await all_(
        db, "SELECT path FROM profile_photos UNION ALL SELECT path FROM interest_photos"
    )
    # Ravi's practice persona has a session too, so the walk sees a persona's view where a
    # route allows one; personas have no phone, but nothing stops a token being made.
    loop = FullLoop(
        app=app,
        client=client,
        live_url=live_url,
        db=db,
        callers={"tess": tess_token, "ravi": ravi_token,
                 "kabir": await session_for(db, kabir)},
        ids={"tess": tess, "ravi": ravi, "kabir": kabir, "meera": meera, "arun": arun,
             "ravi_chat": ravi_chat, "kabir_chat": kabir_chat,
             "ravi_premiere": ravi_premiere, "kabir_premiere": kabir_premiere},
    )
    chat_ids = [chat_id for (chat_id,) in await all_(db, "SELECT id FROM chats ORDER BY id")]
    loop.params = {
        "date_id": [d for (d,) in dates],
        "chat_id": chat_ids,
        "key": [p.replace("\\", "/").rsplit("/", 1)[-1].split(".")[0] for (p,) in keys],
    }
    return loop


__all__ = ["full_loop_client", "FullLoop", "PRIVATE_MARKERS", "TEST_DSN"]
