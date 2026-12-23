import base64
import json
import logging
import traceback

import httpx
import pytest
from pydantic import BaseModel

from pebblin_core.llm.fake import FakeLLM
from pebblin_core.llm.gateway import ROLE_OPTIONS, OllamaGateway
from pebblin_core.llm.types import LLMOutputError, Role

HI = [{"role": "user", "content": "hi"}]


class X(BaseModel):
    x: int


def reply(content: str, **extra) -> httpx.Response:
    return httpx.Response(200, json={"message": {"role": "assistant", "content": content}, **extra})


@pytest.fixture
async def gw(settings):
    async with httpx.AsyncClient() as http:
        yield OllamaGateway(settings, http)


@pytest.fixture
def chat(respx_mock, settings):
    """The mocked Ollama chat endpoint."""
    return respx_mock.post(f"{settings.ollama_url}/api/chat")


def sent(route, i: int = 0) -> dict:
    return json.loads(route.calls[i].request.content)


@pytest.mark.parametrize(
    ("role", "options"),
    [
        (Role.AGENT, {"temperature": 0.8, "num_ctx": 8192}),
        (Role.EDITOR, {"temperature": 0.1, "num_ctx": 16384}),
        (Role.VLM, {"temperature": 0.2, "num_ctx": 4096}),
    ],
)
async def test_request_has_role_options(gw, chat, settings, role, options):
    chat.mock(return_value=reply('{"x":1}'))

    assert await gw.generate_json(role, HI, X) == X(x=1)

    assert sent(chat) == {
        "model": getattr(settings, f"model_{role}"),
        "messages": HI,
        "stream": False,
        "think": False,
        "keep_alive": "30m",
        "format": X.model_json_schema(),
        "options": options,
    }
    assert ROLE_OPTIONS[role] == options
    assert set(chat.calls[0].request.extensions["timeout"].values()) == {180}


async def test_generate_text_returns_content_without_format(gw, chat):
    chat.mock(return_value=reply("hello there"))

    assert await gw.generate_text(Role.AGENT, HI) == "hello there"

    assert "format" not in sent(chat)
    assert sent(chat)["think"] is False


async def test_images_go_base64_on_the_last_user_message(gw, chat):
    chat.mock(return_value=reply('{"x":1}'))
    messages = [
        {"role": "system", "content": "s"},
        {"role": "user", "content": "first"},
        {"role": "user", "content": "describe"},
    ]

    await gw.generate_json(Role.VLM, messages, X, images=[b"\x89PNG", b"jpg"])

    assert sent(chat)["messages"] == [
        messages[0],
        messages[1],
        {**messages[2], "images": [base64.b64encode(b).decode() for b in (b"\x89PNG", b"jpg")]},
    ]
    assert "images" not in messages[2]


async def test_invalid_output_is_retried(gw, chat):
    chat.mock(side_effect=[reply("not json"), reply('{"x":"many"}'), reply('{"x":3}')])

    assert await gw.generate_json(Role.AGENT, HI, X) == X(x=3)
    assert chat.call_count == 3


async def test_invalid_json_three_tries_then_raises(gw, chat):
    chat.mock(return_value=reply("CANARY-123 not json"))

    with pytest.raises(LLMOutputError) as raised:
        await gw.generate_json(Role.AGENT, HI, X)

    assert chat.call_count == 3
    # Callers log tracebacks, so the model's text must not travel with the exception.
    assert "CANARY-123" not in "".join(traceback.format_exception(raised.value))


async def test_http_error_is_not_retried(gw, chat):
    chat.mock(return_value=httpx.Response(500, json={"error": "boom"}))

    with pytest.raises(httpx.HTTPStatusError):
        await gw.generate_json(Role.AGENT, HI, X)

    assert chat.call_count == 1


async def test_logs_have_no_content(gw, chat, settings, caplog):
    caplog.set_level(logging.DEBUG)
    chat.mock(
        side_effect=[
            reply("CANARY-123"),
            reply('{"x":1,"note":"CANARY-123"}', prompt_eval_count=17, eval_count=5),
        ]
    )

    await gw.generate_json(Role.EDITOR, [{"role": "user", "content": "CANARY-123"}], X)

    assert "CANARY-123" not in caplog.text
    logged = [r.getMessage() for r in caplog.records if r.name == "pebblin_core.llm.gateway"]
    assert f"role=editor model={settings.model_editor}" in logged[-1]
    assert "latency=" in logged[-1]
    assert "prompt_tokens=17 output_tokens=5" in logged[-1]


async def test_fake_plays_the_script_and_records_calls():
    llm = FakeLLM([X(x=1), "some text", lambda messages: X(x=len(messages))])

    assert await llm.generate_json(Role.AGENT, HI, X) == X(x=1)
    assert await llm.generate_text(Role.EDITOR, HI) == "some text"
    assert await llm.generate_json(Role.VLM, HI * 2, X, images=[b"i"]) == X(x=2)

    assert [(c.role, c.messages, c.schema, c.images) for c in llm.calls] == [
        (Role.AGENT, HI, X, None),
        (Role.EDITOR, HI, None, None),
        (Role.VLM, HI * 2, X, [b"i"]),
    ]


async def test_fake_recorded_messages_do_not_change_afterwards():
    llm = FakeLLM(["a"])
    messages = list(HI)

    await llm.generate_text(Role.AGENT, messages)
    messages.append({"role": "assistant", "content": "a"})

    assert llm.calls[0].messages == HI


async def test_fake_raises_scripted_exceptions():
    llm = FakeLLM([LLMOutputError("scripted")])

    with pytest.raises(LLMOutputError, match="scripted"):
        await llm.generate_json(Role.AGENT, HI, X)


async def test_fake_validates_a_string_given_for_json():
    llm = FakeLLM(['{"x":4}', "not json"])

    assert await llm.generate_json(Role.AGENT, HI, X) == X(x=4)
    with pytest.raises(LLMOutputError):
        await llm.generate_json(Role.AGENT, HI, X)


class Y(BaseModel):
    y: str


async def test_fake_rejects_a_script_that_does_not_fit_the_call():
    llm = FakeLLM([Y(y="a"), X(x=1)])

    with pytest.raises(TypeError, match="X"):
        await llm.generate_json(Role.AGENT, HI, X)
    with pytest.raises(TypeError, match="text"):
        await llm.generate_text(Role.AGENT, HI)
    with pytest.raises(AssertionError, match="script exhausted"):
        await llm.generate_text(Role.AGENT, HI)
