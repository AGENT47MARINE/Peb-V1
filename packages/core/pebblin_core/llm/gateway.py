"""The Ollama-backed `LLM`. Logs name the role, model, latency and token counts, never content.

A model swap unloads the previous model first (A-I4): the worker runs one call at a time, and
the editor needs the whole GPU. A failed call is logged with Ollama's own short error.
"""

import base64
import logging
import time

import httpx
from pydantic import BaseModel, ValidationError

from pebblin_core.config import Settings
from pebblin_core.llm.types import LLM, LLMOutputError, Message, Role

log = logging.getLogger(__name__)

ROLE_OPTIONS: dict[Role, dict] = {
    Role.AGENT: {"temperature": 0.8, "num_ctx": 8192},
    Role.EDITOR: {"temperature": 0.1, "num_ctx": 16384},
    Role.VLM: {"temperature": 0.2, "num_ctx": 4096},
}
KEEP_ALIVE = "30m"
TIMEOUT_SECONDS = 180
"""Agent and VLM calls; the editor's is `Settings.editor_timeout_seconds`."""
UNLOAD_TIMEOUT_SECONDS = 60
JSON_ATTEMPTS = 3
ERROR_CHARS = 200
"""How much of Ollama's `error` string is logged."""


class OllamaGateway(LLM):
    def __init__(self, settings: Settings, http: httpx.AsyncClient) -> None:
        self._settings = settings
        self._http = http
        self._loaded: str | None = None

    async def generate_json[T: BaseModel](
        self,
        role: Role,
        messages: list[Message],
        schema: type[T],
        *,
        images: list[bytes] | None = None,
    ) -> T:
        if images:
            messages = _attach_images(messages, images)
        output_format = schema.model_json_schema()
        for attempt in range(1, JSON_ATTEMPTS + 1):
            content = await self._chat(role, messages, format=output_format)
            try:
                return schema.model_validate_json(content)
            except ValidationError as error:
                # Only the count: the error's text quotes the model's output.
                log.warning(
                    "invalid output role=%s schema=%s attempt=%d errors=%d",
                    role, schema.__name__, attempt, error.error_count(),
                )
        raise LLMOutputError(
            f"{role} output did not fit {schema.__name__} after {JSON_ATTEMPTS} attempts"
        )

    async def generate_text(self, role: Role, messages: list[Message]) -> str:
        return await self._chat(role, messages)

    async def _chat(self, role: Role, messages: list[Message], **extra) -> str:
        model = getattr(self._settings, f"model_{role}")
        await self._swap_to(model)
        timeout = (
            self._settings.editor_timeout_seconds if role is Role.EDITOR else TIMEOUT_SECONDS
        )
        started = time.perf_counter()
        try:
            response = await self._http.post(
                f"{self._settings.ollama_url}/api/chat",
                json={
                    "model": model,
                    "messages": messages,
                    "stream": False,
                    "think": False,
                    "keep_alive": KEEP_ALIVE,
                    "options": ROLE_OPTIONS[role],
                    **extra,
                },
                timeout=timeout,
            )
            response.raise_for_status()
        except httpx.HTTPError as error:
            failed = error.response if isinstance(error, httpx.HTTPStatusError) else None
            status = failed.status_code if failed is not None else None
            log.warning(
                "chat failed role=%s model=%s status=%s error=%s ollama_error=%r",
                role, model, status, type(error).__name__,
                _ollama_error(failed) if failed is not None else None,
            )
            raise
        try:
            body = response.json()
            content = body["message"]["content"]
        except (ValueError, KeyError, TypeError):
            content = None
        if not isinstance(content, str):
            # Nothing of the body is logged or raised: it may hold the model's text.
            log.warning("malformed reply role=%s model=%s", role, model)
            raise LLMOutputError(f"{role} reply from Ollama had no message content")
        log.info(
            "chat role=%s model=%s latency=%.2fs prompt_tokens=%s output_tokens=%s",
            role, model, time.perf_counter() - started,
            body.get("prompt_eval_count"), body.get("eval_count"),
        )
        return content

    async def _swap_to(self, model: str) -> None:
        """Unload the model used last if it is not `model` (keep_alive 0 frees its memory).
        A failed unload is logged and the call goes on: Ollama can still evict it."""
        previous, self._loaded = self._loaded, model
        if previous is None or previous == model:
            return
        try:
            response = await self._http.post(
                f"{self._settings.ollama_url}/api/generate",
                json={"model": previous, "keep_alive": 0},
                timeout=UNLOAD_TIMEOUT_SECONDS,
            )
            response.raise_for_status()
        except httpx.HTTPError as error:
            log.warning("unload failed model=%s error=%s", previous, type(error).__name__)
        else:
            log.info("unloaded model=%s for model=%s", previous, model)


def _ollama_error(response: httpx.Response) -> str | None:
    """Ollama's short `error` string from a failed response, cut to `ERROR_CHARS`."""
    try:
        error = response.json().get("error")
    except (ValueError, AttributeError):
        return None
    return error[:ERROR_CHARS] if isinstance(error, str) else None


def _attach_images(messages: list[Message], images: list[bytes]) -> list[dict]:
    """A copy of `messages` with the images, base64, on the last user message."""
    last = max(i for i, message in enumerate(messages) if message["role"] == "user")
    encoded = [base64.b64encode(image).decode() for image in images]
    return [{**m, "images": encoded} if i == last else m for i, m in enumerate(messages)]
