from datetime import date

import pytest

from pebblin_core.geo import snap
from pebblin_core.llm.fake import FakeLLM
from pebblin_worker.handlers import Deps
from trailers_helpers import DRAFT, worker

MUMBAI = snap(19.0760, 72.8777)


@pytest.fixture
def fake_editor() -> FakeLLM:
    """An editor that writes `DRAFT` once: three good quotes and one flagged turn."""
    return FakeLLM([DRAFT])


@pytest.fixture
def deps(fake_editor) -> Deps:
    return worker(fake_editor)


@pytest.fixture
def person(make_users):
    """`await person("Asha", ai_mode="ask")`: an onboarded user, in Scout mode unless told."""

    async def make(first_name: str, ai_mode: str = "scout", **columns) -> int:
        [user_id] = await make_users(
            1,
            first_name=first_name,
            ai_mode=ai_mode,
            birth_date=date(1998, 7, 14),
            h3_cell=MUMBAI.h3_cell,
            onboarding_complete=True,
            **columns,
        )
        return user_id

    return make


@pytest.fixture
async def pair(person) -> tuple[int, int]:
    """Asha and Ravi, both scouting."""
    return await person("Asha"), await person("Ravi")
