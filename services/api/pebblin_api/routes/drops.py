"""The Date Drop, and "Likes you" (spec 5.5).

A card shows a person as other testers see them: never a score, and never a prompt answer
that holds one of their never-share values. A trailer card carries the trailer's view model.
"""

from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from psycopg import AsyncConnection
from psycopg.rows import dict_row, tuple_row
from pydantic import BaseModel

from pebblin_api import deps
from pebblin_api.deps import Conn, CurrentUser
from pebblin_core import drops
from pebblin_core.dates.trailers import TrailerView, trailer_view
from pebblin_core.geo import distance_band
from pebblin_core.matching.intents import without_trailer
from pebblin_core.persona import build
from pebblin_core.persona.card import PromptAnswer
from pebblin_core.persona.store import load_prompts
from pebblin_core.photos.store import photo_url
from pebblin_core.taxonomy import load_taxonomy

router = APIRouter()


class Person(BaseModel):
    user_id: int
    first_name: str | None
    age: int | None
    distance_band: str | None
    is_synthetic: bool
    """The app shows the "AI persona" badge."""
    avatar_seed: str | None
    """For an AI persona, drawn by the app."""
    photo_url: str | None
    """A tester's first profile photo."""
    prompts: list[PromptAnswer]
    interests: list[str]


class DropItem(BaseModel):
    item_id: int
    kind: Literal["trailer", "plain"]
    person: Person
    trailer: TrailerView | None
    like_label: str
    """"Interested" on a trailer; on a plain card "Send my agent" for an Ask-me-first
    user, unless the other person is Off (no date can run) or the pair's date is done and
    will have no trailer, else "Like"."""
    trailer_ready: bool
    """A trailer card whose agent the user sent: "Trailer ready", listed first."""
    agent_on_date: bool
    """The user has liked them and their agents are on a date: a trailer is coming."""


class Drop(BaseModel):
    items: list[DropItem]
    empty_reason: str | None
    """When there are no items and no first drop is being prepared: the exact copy."""
    preparing_eta_min: int | None
    """While the first drop is prepared: "Your first drop is being prepared, about {n} min"."""


class LikeCard(BaseModel):
    person: Person
    like_label: str


class LikesYou(BaseModel):
    items: list[LikeCard]


class CardAction(BaseModel):
    action: Literal["like", "interested", "pass"]


class LikerAction(BaseModel):
    action: Literal["like", "pass"]
    """The "Likes you" card offers Like and Pass only (final review C minor)."""


class Acted(BaseModel):
    item_id: int
    status: Literal["preparing", "plain", "trailer", "acted", "expired", "withdrawn"]
    """The card's status now: "acted" once it has left the list; "preparing" while the
    agents are on a date."""
    chat_id: int | None
    """The pair's chat, once both are interested."""


_PEOPLE = """
SELECT u.id, u.first_name, u.birth_date, u.is_synthetic, u.avatar_seed,
       ST_Distance(me.geo, u.geo) / 1000 AS km,
       (SELECT p.path FROM profile_photos p WHERE p.user_id = u.id
        ORDER BY p.position, p.id LIMIT 1) AS photo,
       (SELECT f.value FROM persona_fields f WHERE f.user_id = u.id AND f.path = 'prompts'
        AND f.valid_to IS NULL) AS prompts,
       ARRAY(SELECT t.tag_id FROM photo_tags t WHERE t.user_id = u.id
             AND t.status = 'accepted') AS tags,
       ARRAY(SELECT n.value FROM never_share n WHERE n.user_id = u.id) AS never_share
FROM users u, users me
WHERE me.id = %(viewer)s AND u.id = ANY(%(ids)s)
"""


async def people(conn: AsyncConnection, viewer: int, ids: list[int]) -> dict[int, Person]:
    """The cards of these people as `viewer` sees them, by user id."""
    cur = conn.cursor(row_factory=dict_row)
    await cur.execute(_PEOPLE, {"viewer": viewer, "ids": ids})
    questions, taxonomy, today = load_prompts(), load_taxonomy(), build.today()
    cards = {}
    for row in await cur.fetchall():
        tags = set(row["tags"])
        # The card's own first name is theirs to say (A31c), even inside a never-share name.
        own = [row["first_name"] or ""]
        cards[row["id"]] = Person(
            user_id=row["id"],
            first_name=row["first_name"],
            age=build.age_on(row["birth_date"], today) if row["birth_date"] else None,
            distance_band=distance_band(row["km"]) if row["km"] is not None else None,
            is_synthetic=row["is_synthetic"],
            avatar_seed=row["avatar_seed"],
            photo_url=photo_url(row["photo"]) if row["photo"] else None,
            prompts=[
                PromptAnswer(question=questions[a["prompt_id"]].text, answer=a["answer"])
                for a in row["prompts"] or []
                if a["prompt_id"] in questions
                and not build.leaks(a["answer"], row["never_share"], own)
            ],
            interests=[tag.label for tag_id, tag in taxonomy.items() if tag_id in tags],
        )
    return cards


async def _plain_labels(conn: AsyncConnection, viewer: int, ids: list[int]) -> dict[int, str]:
    """The button of a plain card of each of these people, by user id: it depends on both
    people's AI modes, and on whether the pair's date will bring a trailer."""
    cur = conn.cursor(row_factory=tuple_row)
    await cur.execute("SELECT id, ai_mode FROM users WHERE id = ANY(%s)", ([viewer, *ids],))
    modes = dict(await cur.fetchall())
    ended = await without_trailer(conn, viewer, ids) if modes[viewer] == "ask" else set()
    return {uid: drops.plain_label(modes[viewer], modes[uid], uid in ended) for uid in ids}


@router.get("/drop")
async def get_drop(user: CurrentUser, conn: Conn, request: Request) -> Drop:
    """The user's open cards, newest first: a trailer they sent their agent for moves to the
    top. A drop not yet delivered shows none of its cards."""
    settings = request.app.state.settings
    cur = conn.cursor(row_factory=dict_row)
    await cur.execute(
        "SELECT i.id, i.target_id, i.status, i.date_id, EXISTS (SELECT 1 FROM pair_intents p "
        "WHERE p.actor_id = i.user_id AND p.target_id = i.target_id "
        "AND p.intent = 'sent_agent') AS sent "
        f"FROM drop_items i WHERE i.user_id = %s AND {drops.VISIBLE} "
        "ORDER BY i.created_at DESC, i.id DESC",
        (user.id,),
    )
    rows = await cur.fetchall()
    targets = [row["target_id"] for row in rows]
    labels = await _plain_labels(conn, user.id, targets)
    cards = await people(conn, user.id, targets)
    items = []
    for row in rows:
        trailer = None
        if row["status"] == "trailer" and row["date_id"] is not None:
            trailer = await trailer_view(conn, row["date_id"])
        kind = "trailer" if trailer else "plain"
        items.append(
            DropItem(
                item_id=row["id"],
                kind=kind,
                person=cards[row["target_id"]],
                trailer=trailer,
                like_label=drops.INTERESTED if trailer else labels[row["target_id"]],
                trailer_ready=trailer is not None and row["sent"],
                agent_on_date=row["status"] == "preparing",
            )
        )
    eta = await drops.first_drop_eta(conn, user.id, settings)
    reason = None
    if not items and eta is None:
        reason = await drops.empty_reason(conn, user.id, settings)
    return Drop(items=items, empty_reason=reason, preparing_eta_min=eta)


@router.post("/drop/{item_id}")
async def act_on_item(
    item_id: int, body: CardAction, user: CurrentUser, conn: Conn, request: Request
) -> Acted:
    """Interested or Pass on a trailer card; Like or Pass on a plain card. 409 when the
    card has changed since it was shown (a plain card became a trailer)."""
    try:
        acted = await drops.act_on_item(
            conn, user.id, item_id, body.action, request.app.state.settings
        )
    except drops.CardChanged:
        raise HTTPException(409, "This card has changed. Refresh your drop.") from None
    if acted is None:
        raise HTTPException(404, "No such card")
    return Acted(item_id=acted.item_id, status=acted.status, chat_id=acted.chat_id)


@router.get("/likes-you")
async def get_likes_you(user: CurrentUser, conn: Conn) -> LikesYou:
    """Plain cards of the people who sent their agent to the user or are interested in them,
    and are not in the user's list."""
    ids = await drops.likes_you(conn, user.id)
    labels = await _plain_labels(conn, user.id, ids)
    cards = await people(conn, user.id, ids)
    return LikesYou(
        items=[LikeCard(person=cards[uid], like_label=labels[uid]) for uid in ids]
    )


@router.post("/likes-you/{user_id}")
async def act_on_liker(
    user_id: int, body: LikerAction, user: CurrentUser, conn: Conn, request: Request
) -> Acted:
    """Like or Pass on someone who has liked the user. 404 unless they have sent their
    agent to the user or are interested in them, neither has blocked the other, and any
    open card the user has for them is one they have been shown."""
    cur = conn.cursor(row_factory=tuple_row)
    await cur.execute("SELECT 1 FROM users WHERE id = %s", (user_id,))
    acted = None
    if user_id != user.id and await cur.fetchone() is not None:
        acted = await drops.act_on_liker(
            conn, user.id, user_id, body.action, request.app.state.settings, deps.utcnow()
        )
    if acted is None:
        raise HTTPException(404, "No such person")
    return Acted(item_id=acted.item_id, status=acted.status, chat_id=acted.chat_id)
