from datetime import UTC, datetime, timedelta

import pytest

from chat_fixtures import blockable_user, chat_partner, owned_chat  # noqa: F401  (fixtures)
from date_fixtures import done_date, live_url, tester_id  # noqa: F401  (fixtures)
from drop_fixtures import drop_tester, liker, man, owned_drop_item  # noqa: F401  (fixtures)
from full_loop import full_loop_client  # noqa: F401  (fixtures)
from pebblin_api.entry_guards import EntryGuards, get_guards
from pebblin_core.guards.pii import CompositePiiDetector, MlPiiDetector, RegexPiiDetector
from photo_fixtures import (  # noqa: F401  (fixtures)
    nsfw_fake,
    owned_interest_photo,
    owned_profile_photo,
    owned_tag,
    tmp_data_dir,
)
from practice_fixtures import make_persona, owned_style_note, tester  # noqa: F401  (fixtures)
from premiere_fixtures import (  # noqa: F401  (fixtures)
    invited_session,
    playing_session,
    premiere_pair,
    ready_premiere,
    watched_premiere,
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


class NoAnalyzer:
    def analyze(self, **kwargs):
        return []


class KnownWords:
    """Stands in for GLiNER: labels these words."""

    LABELS = {"Infosys": "organization", "Netflix": "organization", "Asha": "person"}

    def predict_entities(self, text, labels):
        return [
            {"start": text.index(w), "end": text.index(w) + len(w), "label": label}
            for w, label in self.LABELS.items()
            if w in text
        ]


class WordScore:
    """Stands in for a classifier: certain when `word` is in the text."""

    def __init__(self, word: str):
        self.word = word

    def score(self, text: str) -> float:
        return float(self.word in text.lower())


def stub_models():
    """(detector, injection, toxicity) with the real regexes and no model files."""
    ml = MlPiiDetector(analyzer=NoAnalyzer(), gliner=KnownWords())
    return CompositePiiDetector(RegexPiiDetector(), ml), WordScore("jailbreak"), WordScore("idiot")


@pytest.fixture
def app(app):
    """No API test loads the CPU models."""
    guards = EntryGuards(stub_models)
    app.dependency_overrides[get_guards] = lambda: guards
    return app
