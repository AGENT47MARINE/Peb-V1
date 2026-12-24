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
    timeout = settings.editor_timeout_seconds if role is Role.EDITOR else 180
    assert set(chat.calls[0].request.extensions["timeout"].values()) == {timeout}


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


# --- model-load resilience (A-I4) ---


def test_the_editor_has_its_own_timeout(settings):
    """240 s; a job may outlast the stale window, as its heartbeat keeps it (C8)."""
    assert settings.editor_timeout_seconds == 240


async def test_the_editor_timeout_is_a_setting(chat, settings):
    chat.mock(return_value=reply("ok"))
    async with httpx.AsyncClient() as http:
        gw = OllamaGateway(settings.model_copy(update={"editor_timeout_seconds": 42}), http)
        await gw.generate_text(Role.EDITOR, HI)
    assert set(chat.calls[0].request.extensions["timeout"].values()) == {42}


@pytest.fixture
def unload(respx_mock, settings):
    """The mocked Ollama generate endpoint, which unloads a model given keep_alive 0."""
    return respx_mock.post(f"{settings.ollama_url}/api/generate")


async def test_a_model_swap_unloads_the_previous_model(gw, chat, unload, settings):
    chat.mock(return_value=reply("ok"))
    unload.mock(return_value=httpx.Response(200, json={"done": True}))

    await gw.generate_text(Role.AGENT, HI)
    await gw.generate_text(Role.AGENT, HI)
    assert unload.call_count == 0  # the same model again stays loaded

    await gw.generate_text(Role.EDITOR, HI)
    assert unload.call_count == 1
    assert json.loads(unload.calls[0].request.content) == {
        "model": settings.model_agent, "keep_alive": 0,
    }
    await gw.generate_text(Role.AGENT, HI)
    assert json.loads(unload.calls[1].request.content) == {
        "model": settings.model_editor, "keep_alive": 0,
    }


@pytest.mark.parametrize(
    "failure", [httpx.Response(500, json={"error": "busy"}), httpx.ConnectError("refused")]
)
async def test_a_failed_unload_does_not_stop_the_call(gw, chat, unload, caplog, failure):
    chat.mock(return_value=reply("ok"))
    if isinstance(failure, Exception):
        unload.mock(side_effect=failure)
    else:
        unload.mock(return_value=failure)

    await gw.generate_text(Role.AGENT, HI)
    assert await gw.generate_text(Role.EDITOR, HI) == "ok"
    assert "unload failed" in caplog.text


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, json={"done": True}),
        httpx.Response(200, json={"message": {"role": "assistant"}}),
        httpx.Response(200, json={"message": {"content": None}}),
        httpx.Response(200, json=["CANARY-123"]),
        httpx.Response(200, text="CANARY-123 not json"),
    ],
)
async def test_a_malformed_reply_is_an_output_error(gw, chat, response):
    chat.mock(return_value=response)

    with pytest.raises(LLMOutputError) as raised:
        await gw.generate_text(Role.AGENT, HI)
    assert not isinstance(raised.value, KeyError)
    assert "CANARY-123" not in "".join(traceback.format_exception(raised.value))


async def test_a_failed_call_is_logged_with_ollamas_error_and_no_content(
    gw, chat, settings, caplog
):
    caplog.set_level(logging.INFO)
    chat.mock(return_value=httpx.Response(
        500, json={"error": "llama runner process has terminated: exit status 2"}
    ))

    with pytest.raises(httpx.HTTPStatusError):
        await gw.generate_text(Role.EDITOR, [{"role": "user", "content": "CANARY-123"}])

    assert "CANARY-123" not in caplog.text
    logged = [r.getMessage() for r in caplog.records if r.name == "pebblin_core.llm.gateway"]
    assert f"role=editor model={settings.model_editor}" in logged[-1]
    assert "status=500" in logged[-1] and "HTTPStatusError" in logged[-1]
    assert "llama runner process has terminated: exit status 2" in logged[-1]


async def test_ollamas_error_is_cut_short(gw, chat, caplog):
    chat.mock(return_value=httpx.Response(500, json={"error": "x" * 5000}))
    with pytest.raises(httpx.HTTPStatusError):
        await gw.generate_text(Role.AGENT, HI)
    assert "x" * 200 in caplog.text and "x" * 201 not in caplog.text


async def test_a_dropped_connection_is_logged_by_class(gw, chat, settings, caplog):
    chat.mock(side_effect=httpx.ConnectError("refused"))
    with pytest.raises(httpx.ConnectError):
        await gw.generate_text(Role.AGENT, HI)
    logged = [r.getMessage() for r in caplog.records if r.name == "pebblin_core.llm.gateway"]
    assert f"role=agent model={settings.model_agent}" in logged[-1]
    assert "ConnectError" in logged[-1]
