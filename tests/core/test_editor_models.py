"""The editor against the real editor model in Ollama. Run with `-m models`."""

import re

import httpx
import pytest

from pebblin_core.dates.editor import FALLBACK_ASK, review_premiere, write_trailer
from pebblin_core.dates.engine import TurnGuards
from pebblin_core.guards.output import OutputChecker
from pebblin_core.guards.pii import RegexPiiDetector
from pebblin_core.llm.gateway import OllamaGateway
from test_editor import LINES, A_chai, B_chai, ByText, stored

pytestmark = pytest.mark.models

BANNED = re.compile(r"compatible|perfect|soulmate|%|\d", re.IGNORECASE)
# A letter left in place of a name. "A" before a lowercase word may be the article.
LEFT_LETTER = re.compile(r"(?<![\w'’])(?:B|A(?!\s+[a-z]))(?![\w'’-])")


class Recording:
    """The real gateway, keeping every prompt it was sent."""

    def __init__(self, gateway):
        self._gateway = gateway
        self.prompts: list[str] = []

    async def generate_json(self, role, messages, schema, *, images=None):
        self.prompts.append("\n".join(m["content"] for m in messages))
        return await self._gateway.generate_json(role, messages, schema, images=images)


@pytest.fixture
async def editor(settings):
    async with httpx.AsyncClient() as http:
        yield Recording(OllamaGateway(settings, http))


def guards():
    return TurnGuards(OutputChecker(RegexPiiDetector()), ByText(), ByText())


async def test_real_trailer_keeps_every_rule(editor):
    turns = [stored(i, line) for i, line in enumerate(LINES)]
    r = await write_trailer(editor, turns, A_chai, B_chai, guards=guards(), ns_a=[], ns_b=[])
    t = r.trailer
    assert 1 <= len(t.best_lines) <= 3
    for quote in t.best_lines:
        assert quote.text.lower() in turns[quote.turn].response.lower()
        assert quote.speaker == turns[quote.turn].speaker
    assert t.why_click and not BANNED.search(t.why_click)
    assert len(t.icebreaker) <= 140
    for text in (t.why_click, t.worth_knowing or "", t.icebreaker):
        assert not LEFT_LETTER.search(text), text
    for prompt in editor.prompts:
        assert "asha" not in prompt.lower() and "ravi" not in prompt.lower()
    assert all(1 <= v <= 5 for v in r.signals.model_dump().values())
    print("\n", r.model_dump_json(indent=2))


async def test_real_premiere_review(editor):
    turns = [stored(i, line) for i, line in enumerate(LINES * 2)]
    turns = [t.model_copy(update={"idx": i, "speaker": "ab"[i % 2]}) for i, t in enumerate(turns)]
    r = await review_premiere(editor, turns, A_chai, B_chai, guards=guards(), ns_a=[], ns_b=[])
    assert len(r.default_moments) == 3 and len(set(r.default_moments)) == 3
    assert all(0 <= m < len(turns) for m in r.default_moments)
    assert r.ask_in_person and r.ask_in_person != FALLBACK_ASK
    print("\n", r.model_dump_json(indent=2))
