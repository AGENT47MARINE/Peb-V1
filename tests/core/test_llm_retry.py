"""pebblin_core.llm.retry: a call whose model failed to load is tried again (A-I4)."""

import logging

import httpx
import pytest
from pydantic import BaseModel

from pebblin_core.llm.fake import FakeLLM
from pebblin_core.llm.retry import RetryingLLM, is_load_failure
from pebblin_core.llm.types import LLMOutputError, Role


class X(BaseModel):
    x: int


def server_error(status: int = 500) -> httpx.HTTPStatusError:
    request = httpx.Request("POST", "http://localhost:11434/api/chat")
    return httpx.HTTPStatusError(
        "error", request=request, response=httpx.Response(status, request=request)
    )


class Waits(list):
    async def __call__(self, seconds: float) -> None:
        self.append(seconds)


@pytest.mark.parametrize(
    ("error", "load", "load_without_timeouts"),
    [
        (server_error(500), True, True),
        (server_error(503), True, True),
        (server_error(400), False, False),
        (server_error(404), False, False),
        (httpx.ConnectError("refused"), True, True),
        (httpx.RemoteProtocolError("dropped"), True, True),
        (httpx.ReadTimeout("slow"), True, False),
        (httpx.ConnectTimeout("slow"), True, False),
        (LLMOutputError("bad json"), False, False),
        (ValueError(), False, False),
    ],
)
def test_what_counts_as_a_load_failure(error, load, load_without_timeouts):
    assert is_load_failure(error) is load
    assert is_load_failure(error, timeouts=False) is load_without_timeouts


async def test_a_load_failure_is_retried_after_each_wait():
    waits = Waits()
    inner = FakeLLM([server_error(), httpx.ConnectError("refused"), X(x=3)])
    llm = RetryingLLM(inner, backoff=(15, 45), sleep=waits)

    assert await llm.generate_json(Role.EDITOR, [], X) == X(x=3)
    assert waits == [15, 45] and llm.retries == 2 and len(inner.calls) == 3


async def test_it_gives_up_after_the_last_wait():
    inner = FakeLLM([server_error()] * 3)
    llm = RetryingLLM(inner, backoff=(1, 1), sleep=Waits())
    with pytest.raises(httpx.HTTPStatusError):
        await llm.generate_text(Role.AGENT, [])
    assert len(inner.calls) == 3


async def test_timeouts_can_be_left_alone():
    inner = FakeLLM([httpx.ReadTimeout("slow"), "ok"])
    llm = RetryingLLM(inner, backoff=(1,), sleep=Waits(), retry_timeouts=False)
    with pytest.raises(httpx.ReadTimeout):
        await llm.generate_text(Role.EDITOR, [])
    assert len(inner.calls) == 1


async def test_each_retry_is_logged_and_reported_without_content(caplog):
    caplog.set_level(logging.INFO)
    seen = []
    inner = FakeLLM([httpx.ConnectError("CANARY-123"), "ok"])
    llm = RetryingLLM(
        inner, backoff=(15,), sleep=Waits(), on_retry=lambda error, wait: seen.append(wait)
    )

    assert await llm.generate_text(Role.AGENT, [{"role": "user", "content": "CANARY-123"}]) == "ok"
    assert seen == [15]
    assert "role=agent" in caplog.text and "ConnectError" in caplog.text
    assert "CANARY-123" not in caplog.text


@pytest.mark.parametrize("error", [LLMOutputError("bad"), server_error(400), ValueError()])
async def test_other_failures_are_not_retried(error):
    inner = FakeLLM([error])
    with pytest.raises(type(error)):
        await RetryingLLM(inner, backoff=(1,), sleep=Waits()).generate_json(Role.AGENT, [], X)
    assert len(inner.calls) == 1


def test_phase0_uses_the_same_wrapper():
    from pebblin_core.validity import phase0

    assert issubclass(phase0.RetryingLLM, RetryingLLM)
    assert phase0._is_load_failure is is_load_failure
