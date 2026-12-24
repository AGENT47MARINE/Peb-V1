"""pebblin_worker.main: the gateway's wrapper (A-I4), the remote Ollama guard (A-I5) and
the guard models warmed at start (item 9). No database, no models: the parts are stubbed."""

import logging
import threading
from contextlib import asynccontextmanager

import httpx
import pytest

from pebblin_core.llm.fake import FakeLLM
from pebblin_core.llm.retry import RetryingLLM
from pebblin_core.llm.types import Role
from pebblin_worker import main


class FakePool:
    closed = False

    @asynccontextmanager
    async def connection(self):
        yield object()

    async def close(self):
        self.closed = True


@pytest.fixture
def started(monkeypatch):
    """Stubs everything `main` starts; returns what it saw."""
    seen: dict = {"loop_thread": threading.get_ident(), "order": []}
    pool = FakePool()

    async def get_pool(settings):
        seen["pool"] = True
        return pool

    async def noop(*args, **kwargs):
        return None

    def load_turn_guards():
        seen["guards_thread"] = threading.get_ident()
        return "guards"

    async def job_loop(pool, deps, worker_id):
        seen["deps"] = deps
        seen["order"].append(("jobs", worker_id))

    def step(name):
        async def record(conn, *args):
            seen["order"].append((name, *args))

        return record

    monkeypatch.setattr(main, "get_pool", get_pool)
    monkeypatch.setattr(main, "recover_at_start", step("recover"))
    monkeypatch.setattr(main, "requeue_pending_photos", step("photos"))
    monkeypatch.setattr(main, "recover_dates", step("dates"))
    monkeypatch.setattr(main, "load_turn_guards", load_turn_guards)
    monkeypatch.setattr(main, "_job_loop", job_loop)
    monkeypatch.setattr(main, "_tick_loop", noop)
    monkeypatch.setattr(main, "NsfwClassifier", lambda *a, **k: "nsfw")
    monkeypatch.setattr(main, "SiglipShortlister", lambda *a, **k: "siglip")
    monkeypatch.setattr(main, "BgeM3Embedder", lambda *a, **k: "bge")
    monkeypatch.delenv("PEBBLIN_ALLOW_REMOTE_OLLAMA", raising=False)
    seen["pool_object"] = pool
    return seen


# --- A-I4: the gateway is wrapped ---


async def test_the_worker_wraps_the_gateway_in_retries(started, settings):
    await main.main(settings)

    llm = started["deps"].llm
    assert isinstance(llm, RetryingLLM)
    assert llm.backoff == main.WORKER_BACKOFF == (15.0, 45.0)
    # A timed-out call is not tried again: it would hold the one worker for another
    # whole timeout.
    assert llm.retry_timeouts is False
    assert started["pool_object"].closed


async def test_the_wrapper_retries_a_failed_load_and_not_a_timeout(settings):
    async with httpx.AsyncClient() as http:
        llm = main.make_llm(settings, http)
    waits: list[float] = []

    async def sleep(seconds):
        waits.append(seconds)

    llm._sleep = sleep
    llm._inner = FakeLLM([httpx.ConnectError("refused"), "ok", httpx.ReadTimeout("slow")])
    assert await llm.generate_text(Role.AGENT, []) == "ok"
    assert waits == [15.0]
    with pytest.raises(httpx.ReadTimeout):
        await llm.generate_text(Role.AGENT, [])


# --- final integration 7: jobs left running are taken back at start ---


async def test_the_worker_takes_back_jobs_left_running_before_its_first_job(started, settings):
    """Crash recovery does not wait out the stale window: before anything else,
    the worker recovers every job another worker id left running, with its own id."""
    await main.main(settings)

    [recover, photos, dates, jobs] = started["order"]
    worker_id = jobs[1]
    assert recover == ("recover", worker_id)
    assert (photos, dates) == (("photos",), ("dates",))


async def test_a_failed_recovery_at_start_is_logged_and_the_worker_goes_on(
    started, settings, monkeypatch, caplog
):
    """C7: recover_at_start may fail (a dead hook, a lock); the worker logs the class name
    and still requeues photos, resumes dates and runs jobs."""

    async def broken(conn, worker_id):
        raise RuntimeError("deadlock detected")

    monkeypatch.setattr(main, "recover_at_start", broken)
    await main.main(settings)

    assert [step[0] for step in started["order"]] == ["photos", "dates", "jobs"]
    assert "recovering jobs at start failed: RuntimeError" in caplog.text


# --- item 9: the guard models are loaded at start, off the event loop ---


async def test_the_turn_guards_are_warmed_at_start_in_a_thread(started, settings):
    await main.main(settings)

    assert started["deps"].turn_guards == "guards"
    assert started["guards_thread"] != started["loop_thread"]


async def test_a_guard_model_that_will_not_load_does_not_stop_the_worker(
    started, settings, monkeypatch, caplog
):
    def broken():
        raise RuntimeError("no snapshot")

    monkeypatch.setattr(main, "load_turn_guards", broken)
    await main.main(settings)

    assert started["deps"].turn_guards is None  # the first date turn tries again
    assert "turn guards did not load: RuntimeError" in caplog.text


# --- A-I5: a remote Ollama only when asked for ---


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost:11434",
        "http://127.0.0.1:11434",
        "http://127.0.1.1:11434",
        "http://[::1]:11434",
        "http://LOCALHOST:11434",
        "http://localhost.:11434",
        "http://127.255.255.254:11434",
    ],
)
async def test_a_loopback_ollama_is_fine(started, settings, url):
    await main.main(settings.model_copy(update={"ollama_url": url}))
    assert started["deps"] is not None


@pytest.mark.parametrize(
    "url",
    [
        "http://192.168.1.20:11434",
        "http://friends-pc.local:11434",
        "http://0.0.0.0:11434",
        "https://ollama.example.com",
        "http://localhost.example.com:11434",
        # C10: a *.localhost name may resolve anywhere a resolver says.
        "http://ollama.localhost:11434",
        "http://friends-pc.localhost.:11434",
    ],
)
async def test_a_remote_ollama_is_refused_without_the_flag(started, settings, url):
    with pytest.raises(SystemExit, match="PEBBLIN_ALLOW_REMOTE_OLLAMA=1"):
        await main.main(settings.model_copy(update={"ollama_url": url}))
    assert "pool" not in started  # refused before anything starts


async def test_a_remote_ollama_is_allowed_with_the_flag_and_a_loud_warning(
    started, settings, monkeypatch, caplog
):
    monkeypatch.setenv("PEBBLIN_ALLOW_REMOTE_OLLAMA", "1")
    caplog.set_level(logging.WARNING)

    await main.main(settings.model_copy(update={"ollama_url": "http://192.168.1.20:11434"}))

    assert started["deps"] is not None
    warning = [r for r in caplog.records if r.levelno >= logging.WARNING and "192.168.1.20" in
               r.getMessage()]
    assert warning and "REMOTE" in warning[0].getMessage()


@pytest.mark.parametrize("flag", ["0", "", "yes", "true"])
async def test_only_1_allows_a_remote_ollama(started, settings, monkeypatch, flag):
    monkeypatch.setenv("PEBBLIN_ALLOW_REMOTE_OLLAMA", flag)
    with pytest.raises(SystemExit):
        await main.main(settings.model_copy(update={"ollama_url": "http://10.0.0.5:11434"}))
