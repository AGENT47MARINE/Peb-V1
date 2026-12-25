"""The CPU models behind `check_entry`, held once per API process."""

import asyncio
import threading
from collections.abc import Callable

from fastapi import Request

from pebblin_core.guards.entry import EntryKind, EntryResult, check_entry
from pebblin_core.guards.injection import InjectionClassifier
from pebblin_core.guards.pii import CompositePiiDetector, MlPiiDetector, RegexPiiDetector
from pebblin_core.guards.toxicity import ToxicityClassifier


def load_models() -> tuple:
    """(detector, injection, toxicity), as `check_entry` takes them."""
    detector = CompositePiiDetector(RegexPiiDetector(), MlPiiDetector())
    return detector, InjectionClassifier(), ToxicityClassifier()


class EntryGuards:
    """Loads the models at the first check, and runs them off the event loop."""

    def __init__(self, load: Callable[[], tuple] = load_models):
        self._load = load
        self._models = None
        self._lock = threading.Lock()  # one load, and one thread in the tokenizers at a time

    def warm(self) -> None:
        """Load the models now, as the API starts, so no request waits for the load while
        it holds the lock. Blocking: run it in a thread."""
        with self._lock:
            if self._models is None:
                self._models = self._load()

    def _check(self, texts: list[str], kind: EntryKind) -> list[EntryResult]:
        with self._lock:
            if self._models is None:
                self._models = self._load()
            return [check_entry(text, *self._models, kind=kind) for text in texts]

    async def check(self, texts: list[str], *, kind: EntryKind) -> list[EntryResult]:
        """`kind="profile"` for a profile answer (basics, prompts, hot takes, share lines),
        which is also checked for directives and role-play; `"name"` for the first name;
        `"base"` for a message to a persona. No default, so a new route has to choose."""
        return await asyncio.to_thread(self._check, texts, kind)


def get_guards(request: Request) -> EntryGuards:
    return request.app.state.guards
