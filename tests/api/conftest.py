from datetime import UTC, datetime, timedelta

import pytest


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
