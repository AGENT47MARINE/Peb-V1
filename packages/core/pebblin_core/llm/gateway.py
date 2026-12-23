"""The Ollama-backed `LLM`. Logs name the role, model, latency and token counts, never content."""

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
JSON_ATTEMPTS = 3


class OllamaGateway(LLM):
    def __init__(self, settings: Settings, http: httpx.AsyncClient) -> None:
        self._settings = settings
        self._http = http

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
        started = time.perf_counter()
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
            timeout=TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        body = response.json()
        log.info(
            "chat role=%s model=%s latency=%.2fs prompt_tokens=%s output_tokens=%s",
            role, model, time.perf_counter() - started,
            body.get("prompt_eval_count"), body.get("eval_count"),
        )
        return body["message"]["content"]


def _attach_images(messages: list[Message], images: list[bytes]) -> list[dict]:
    """A copy of `messages` with the images, base64, on the last user message."""
    last = max(i for i, message in enumerate(messages) if message["role"] == "user")
    encoded = [base64.b64encode(image).decode() for image in images]
    return [{**m, "images": encoded} if i == last else m for i, m in enumerate(messages)]
