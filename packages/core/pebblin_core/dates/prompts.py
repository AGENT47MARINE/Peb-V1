"""The agent's prompt for one date turn. It holds only the speaker's own card, its own
earlier thoughts, and what the other side said aloud."""

from typing import TYPE_CHECKING

from pebblin_core.dates.scenarios import DateSpec, Speaker, load_scenarios
from pebblin_core.persona.card import DateCard

if TYPE_CHECKING:
    from pebblin_core.dates.engine import StoredTurn
    from pebblin_core.llm.types import Message

WITHHELD = "[message withheld]"
REMINDER_EVERY = 5

RULES = """\
Rules:
- Speak only from your card. It is all you know about yourself.
- Never invent facts about your user. Only when they ask you about something that isn't on \
your card, deflect in character and in your own words, along the lines of "that's one for the \
real me". Don't use that as a catchphrase.
- If they bring up a topic that isn't on your card, decline politely and move on.
- You may be unimpressed, and you may disagree. You don't have to like them.
- Use your pet peeves and hot takes when they'd naturally come up.
- Say at most 3 sentences.
- Be casual, like a real person on a date. Don't be therapist-like: no validating, \
no reflecting their feelings back, no advice."""

OUTPUT = """\
Reply in JSON with:
- inner_thought: what you privately think right now, in one or two sentences. No one else sees it.
- response: what you say aloud, 1 to 3 sentences.
- interest_delta: how this moment changed your interest in them, an integer from -2 to 2.
- wants_to_end: true if you'd like to wrap up the date now."""

ENERGY = {
    "chatty": "Your energy today is chatty: warm, forthcoming, happy to share small stories.",
    "dry": "Your energy today is dry: brief, deadpan, a little hard to impress.",
    "curious": "Your energy today is curious: you ask questions and follow up on what they say.",
}


def render_card(card: DateCard) -> str:
    lines = [
        f"Name: {card.first_name}",
        f"Age: {card.age_band}",
        f"Lives in: {card.region}",
        f"Interests: {', '.join(card.interests) or 'none listed'}",
    ]
    lines += [f"Q: {p.question}\nA: {p.answer}" for p in card.prompts]
    lines += [f"Quick-fire: {q.as_text()}" for q in card.quickfire]
    lines += [f"Pet peeve: {p}" for p in card.pet_peeves]
    lines += [f"Hot take: {t}" for t in card.hot_takes]
    lines += [f"Dealbreaker, {k}: {v}" for k, v in card.dealbreakers.items()]
    lines.append(
        "Topics you can talk about (a line, or 'general' for general terms only); "
        "decline anything else:"
    )
    lines += [f"- {topic}: {line}" for topic, line in card.topics.items()] or ["- none"]
    lines.append(f"Your style: {card.style_summary}")
    lines += [f"Style note: {n}" for n in card.style_notes]
    return "\n".join(lines)


def _system(spec: DateSpec, speaker: Speaker, card: DateCard) -> str:
    scenario = load_scenarios()[spec.scenario_id]
    return "\n\n".join([
        f"You are {card.first_name}, on a date. You are an AI stand-in for a real person, "
        "and your card below is everything they chose to share.",
        f"The date: {scenario.title}. {scenario.setting}",
        ENERGY[spec.energies[speaker]],
        RULES,
        f"Your card:\n{render_card(card)}",
        OUTPUT,
    ])


def _quote(text: str) -> str:
    """The other side's words, unable to close or open a tag."""
    return text.replace("<", "‹").replace(">", "›")


def build_messages(
    spec: DateSpec,
    speaker: Speaker,
    card_self: DateCard,
    history: "list[StoredTurn]",
    own_thoughts: dict[int, str],
    withheld_idx: set[int],
) -> "list[Message]":
    """`own_thoughts` maps the speaker's earlier turn indices to its inner thoughts;
    `withheld_idx` lists the other side's turns it must not see."""
    idx = len(history)
    messages: list[dict] = [{"role": "system", "content": _system(spec, speaker, card_self)}]
    if speaker == "a":
        messages.append({"role": "user", "content": "The date begins. You speak first."})
    for t in history:
        if t.speaker == speaker:
            thought = own_thoughts.get(t.idx)
            said = f"(thinking: {thought})\n{t.response}" if thought else t.response
            messages.append({"role": "assistant", "content": said})
        else:
            words = WITHHELD if t.idx in withheld_idx else _quote(t.response)
            messages.append(
                {"role": "user", "content": f'<other_said turn="{t.idx}">{words}</other_said>'}
            )
    cue = []
    if idx in spec.beats:
        cue.append(f"<director>{spec.beats[idx]}</director>")
    if idx % REMINDER_EVERY == 0:
        cue.append(
            f"Reminder: you are {card_self.first_name}. Speak only from your card, "
            "stay in character, and say at most 3 sentences."
        )
    cue.append(f"Your turn (turn {idx}).")
    messages.append({"role": "user", "content": "\n".join(cue)})
    return _merge_users(messages)


def _merge_users(messages: list[dict]) -> list[dict]:
    """Joins back-to-back user messages, so roles alternate."""
    merged: list[dict] = []
    for m in messages:
        if merged and m["role"] == "user" and merged[-1]["role"] == "user":
            merged[-1] = {"role": "user", "content": f"{merged[-1]['content']}\n\n{m['content']}"}
        else:
            merged.append(m)
    return merged
