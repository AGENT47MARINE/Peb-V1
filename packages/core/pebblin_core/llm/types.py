from enum import StrEnum
from typing import Literal, Protocol, TypedDict

from pydantic import BaseModel


class Role(StrEnum):
    AGENT = "agent"
    EDITOR = "editor"
    VLM = "vlm"


class Message(TypedDict):
    role: Literal["system", "user", "assistant"]
    content: str


class LLMOutputError(Exception):
    """The model's output did not fit the schema. Never carries the output itself."""


class LLM(Protocol):
    async def generate_json[T: BaseModel](
        self,
        role: Role,
        messages: list[Message],
        schema: type[T],
        *,
        images: list[bytes] | None = None,
    ) -> T: ...

    async def generate_text(self, role: Role, messages: list[Message]) -> str: ...
