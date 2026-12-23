"""A scripted `LLM` for tests."""

from collections.abc import Callable
from typing import NamedTuple

from pydantic import BaseModel, ValidationError

from pebblin_core.llm.types import LLM, LLMOutputError, Message, Role

type Scripted = BaseModel | str | Exception | Callable[[list[Message]], BaseModel]


class Call(NamedTuple):
    role: Role
    messages: list[Message]
    schema: type[BaseModel] | None  # None for generate_text
    images: list[bytes] | None


class FakeLLM(LLM):
    """Each call takes the next item of `script`: a result, an exception to raise,
    or a function of the messages that returns a result."""

    def __init__(self, script: list[Scripted]) -> None:
        self._script = list(script)
        self.calls: list[Call] = []

    async def generate_json[T: BaseModel](
        self,
        role: Role,
        messages: list[Message],
        schema: type[T],
        *,
        images: list[bytes] | None = None,
    ) -> T:
        item = self._next(Call(role, list(messages), schema, images))
        if isinstance(item, str):
            try:
                return schema.model_validate_json(item)
            except ValidationError:
                raise LLMOutputError(f"{role} output did not fit {schema.__name__}") from None
        if not isinstance(item, schema):
            raise TypeError(f"scripted {type(item).__name__}, but the call wants {schema.__name__}")
        return item

    async def generate_text(self, role: Role, messages: list[Message]) -> str:
        item = self._next(Call(role, list(messages), None, None))
        if not isinstance(item, str):
            raise TypeError(f"scripted {type(item).__name__}, but the call wants text")
        return item

    def _next(self, call: Call):
        self.calls.append(call)
        if not self._script:
            raise AssertionError(f"FakeLLM script exhausted at call {len(self.calls)}")
        item = self._script.pop(0)
        if isinstance(item, Exception):
            raise item
        if callable(item):
            return item(call.messages)
        return item
