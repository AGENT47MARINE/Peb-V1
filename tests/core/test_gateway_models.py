"""Against the real Ollama. Run with `-m models`."""

import httpx
import pytest
from pydantic import BaseModel

from pebblin_core.llm.gateway import OllamaGateway
from pebblin_core.llm.types import Role

pytestmark = pytest.mark.models


class Capital(BaseModel):
    city: str
    country: str


@pytest.fixture
async def gw(settings):
    async with httpx.AsyncClient() as http:
        yield OllamaGateway(settings.model_copy(update={"model_agent": "qwen3:8b"}), http)


async def test_real_json_fits_the_schema(gw):
    answer = await gw.generate_json(
        Role.AGENT, [{"role": "user", "content": "What is the capital of France?"}], Capital
    )
    assert answer.city == "Paris"


async def test_real_text_has_no_thinking(gw):
    text = await gw.generate_text(Role.AGENT, [{"role": "user", "content": "Say hello."}])
    assert text.strip() and "<think>" not in text
