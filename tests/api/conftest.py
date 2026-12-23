from datetime import UTC, datetime, timedelta

import pytest

from photo_fixtures import (  # noqa: F401  (fixtures)
    nsfw_fake,
    owned_interest_photo,
    owned_profile_photo,
    tmp_data_dir,
)


class FrozenClock:
    """The API's clock, stopped. `advance` moves it."""

    def __init__(self) -> None:
        self.now = datetime.now(UTC).replace(microsecond=0)

    def advance(self, **delta: float) -> None:
        self.now += timedelta(**delta)


@pytest.fixture
def frozen_time(monkeypatch) -> FrozenClock:
    clock = FrozenClock()
    monkeypatch.setattr("pebblin_api.deps.utcnow", lambda: clock.now)
    return clock
