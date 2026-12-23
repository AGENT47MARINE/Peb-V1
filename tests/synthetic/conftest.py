import importlib.util
from datetime import date
from pathlib import Path

import pytest

from pebblin_core.llm.fake import FakeLLM
from pebblin_core.persona import build
from synthetic_helpers import StubEmbedder, draft_reply, scripted

SEED_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "seed_synthetic.py"


@pytest.fixture
def fake_llm() -> FakeLLM:
    """One persona draft, then the card's style summary."""
    return scripted(draft_reply(), "Dry, curious and easygoing.")


@pytest.fixture
def fake_llm_bad_tags() -> FakeLLM:
    return scripted(
        draft_reply(tag_ids=["cycling", "astral_projection", "hiking", "running", "swimming", ""])
    )


@pytest.fixture
def embedder() -> StubEmbedder:
    return StubEmbedder()


@pytest.fixture(autouse=True)
def today(monkeypatch):
    """Freeze the date ages are counted on. A test may call it again with another day."""

    def freeze(day: date = date(2026, 12, 24)) -> None:
        monkeypatch.setattr(build, "today", lambda: day)

    freeze()
    return freeze


@pytest.fixture
def seed_script():
    spec = importlib.util.spec_from_file_location("seed_synthetic", SEED_SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
