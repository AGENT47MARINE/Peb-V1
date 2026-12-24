"""A call whose model failed to load is tried again, after a back-off (A-I4).

phi4 has crashed llama-server on load (Task 5), and a model swap on a small GPU can fail the
same way: Ollama answers HTTP 500, or the connection drops. A bad answer is not a load
failure: the gateway and its callers deal with those.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable

import httpx
from pydantic import BaseModel

from pebblin_core.llm.types import LLM, Message, Role

log = logging.getLogger(__name__)

DEFAULT_BACKOFF = (20.0, 60.0, 120.0)
"""Seconds to wait before each retry: 3 retries."""


def is_load_failure(error: BaseException, *, timeouts: bool = True) -> bool:
    """A server error (HTTP 5xx) or a dropped connection. With `timeouts=False` a call that
    timed out is not one: retrying it would hold the one worker for another whole timeout."""
    if isinstance(error, httpx.HTTPStatusError):
        return error.response.status_code >= 500
    if isinstance(error, httpx.TimeoutException):
        return timeouts
    return isinstance(error, httpx.TransportError)


class RetryingLLM(LLM):
    """Retries a call whose model failed to load, after each wait in `backoff`, then gives
    up and raises. `retries` counts the retries. Logs the role and the error's class, never
    content; `on_retry(error, wait)` is called before each wait."""

    def __init__(
        self,
        inner: LLM,
        backoff: tuple[float, ...] = DEFAULT_BACKOFF,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        *,
        retry_timeouts: bool = True,
        on_retry: Callable[[BaseException, float], None] | None = None,
    ) -> None:
        self._inner, self.backoff, self._sleep = inner, tuple(backoff), sleep
        self.retry_timeouts = retry_timeouts
        self._on_retry = on_retry
        self.retries = 0

    async def _call(self, role: Role, make: Callable[[], Awaitable]):
        for wait in (*self.backoff, None):
            try:
                return await make()
            except Exception as error:
                if wait is None or not is_load_failure(error, timeouts=self.retry_timeouts):
                    raise
                self.retries += 1
                log.warning(
                    "model call failed role=%s error=%s; retrying in %.0f s",
                    role, type(error).__name__, wait,
                )
                if self._on_retry:
                    self._on_retry(error, wait)
                await self._sleep(wait)

    async def generate_json[T: BaseModel](
        self, role: Role, messages: list[Message], schema: type[T], *, images=None
    ) -> T:
        return await self._call(
            role, lambda: self._inner.generate_json(role, messages, schema, images=images)
        )

    async def generate_text(self, role: Role, messages: list[Message]) -> str:
        return await self._call(role, lambda: self._inner.generate_text(role, messages))
