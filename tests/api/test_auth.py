import asyncio
import importlib.util
from pathlib import Path

import pytest

from helpers import TEST_DSN, all_

RESET_PIN = Path(__file__).resolve().parents[2] / "scripts" / "reset_pin.py"


async def signup(client, username="asha", pin="1234"):
    return await client.post("/auth/signup", json={"username": username, "pin": pin})


async def login(client, username="asha", pin="1234"):
    return await client.post("/auth/login", json={"username": username, "pin": pin})


def auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


async def test_a_nul_in_a_username_is_refused(client):
    """Final review C minor: 422, not the 500 of Postgres refusing to store it."""
    for path in ("/auth/signup", "/auth/login"):
        response = await client.post(path, json={"username": "as\x00ha", "pin": "1234"})
        assert response.status_code == 422


@pytest.mark.parametrize("path", ["/auth/signup", "/auth/login"])
@pytest.mark.parametrize("pin", ["98x7", "987654321987", 98765, ["98765"]])
async def test_a_refused_pin_is_not_echoed(client, path, pin):
    """T11#10: the default 422 body carried what was typed, the PIN included."""
    response = await client.post(path, json={"username": "asha", "pin": pin})
    assert response.status_code == 422
    [error] = response.json()["detail"]
    assert error.keys() == {"type", "loc", "msg"}
    assert error["loc"][:2] == ["body", "pin"]
    assert "98" not in response.text


async def test_a_broken_json_body_is_not_echoed(client):
    response = await client.post(
        "/auth/signup", content=b'{"username": "asha", "pin": 9876',
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 422
    assert response.json()["detail"][0].keys() == {"type", "loc", "msg"}
    assert "9876" not in response.text and "asha" not in response.text


async def test_a_json_body_over_64_kb_is_refused(client):
    """Final review C minor: only the photo uploads may send more."""
    padding = "x" * (64 * 1024)
    response = await client.post(
        "/auth/signup", json={"username": "asha", "pin": "1234", "padding": padding}
    )
    assert response.status_code == 413
    response = await client.post(
        "/auth/signup", json={"username": "asha", "pin": "1234", "padding": "x" * 1024}
    )
    assert response.status_code == 201


async def test_a_body_without_a_length_is_counted_too(client):
    async def chunks():
        for _ in range(70):
            yield b" " * 1024

    response = await client.post(
        "/auth/signup", content=chunks(), headers={"Content-Type": "application/json"}
    )
    assert response.status_code == 413


async def test_signup_token_opens_me(client):
    response = await signup(client)
    assert response.status_code == 201
    me = await client.get("/me", headers=auth(response.json()["token"]))
    assert me.status_code == 200
    assert me.json()["username"] == "asha"
    assert me.json()["ai_mode"] == "off"
    assert me.json()["onboarding_complete"] is False
    assert "pin_hash" not in me.json()


async def test_pin_is_stored_hashed(client, db):
    await signup(client)
    [(pin_hash,)] = await all_(db, "SELECT pin_hash FROM users")
    assert pin_hash.startswith("$argon2id$")


@pytest.mark.parametrize("pin", ["123", "1234567", "12a4", "12 34", "1234\n", "١٢٣٤"])
async def test_bad_pin_422(client, db, pin):
    assert (await signup(client, pin=pin)).status_code == 422
    assert await all_(db, "SELECT 1 FROM users") == []


@pytest.mark.parametrize("pin", ["1234", "123456"])
async def test_pin_length_limits_accepted(client, pin):
    assert (await signup(client, pin=pin)).status_code == 201


async def test_duplicate_username_409(client):
    await signup(client)
    assert (await signup(client, pin="9999")).status_code == 409


async def test_login(client):
    await signup(client)
    response = await login(client)
    assert response.status_code == 200
    assert (await client.get("/me", headers=auth(response.json()["token"]))).status_code == 200


async def test_wrong_pin_and_unknown_user_look_the_same(client):
    await signup(client)
    wrong, unknown = await login(client, pin="0000"), await login(client, username="nobody")
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json() == unknown.json()


async def test_user_without_a_pin_hash_cannot_log_in(client, make_users):
    await make_users(1, username="synth_1")
    assert (await login(client, username="synth_1")).status_code == 401


async def test_lockout_after_five(client, frozen_time):
    await signup(client)
    for _ in range(5):
        assert (await login(client, pin="0000")).status_code == 401
    response = await login(client)
    assert response.status_code == 423
    assert response.json() == {"retry_after_s": 900}
    frozen_time.advance(minutes=10)
    assert (await login(client)).json() == {"retry_after_s": 300}


async def test_lock_lifts_after_15_minutes(client, frozen_time):
    await signup(client)
    for _ in range(5):
        await login(client, pin="0000")
    frozen_time.advance(minutes=15)
    assert (await login(client, pin="0000")).status_code == 401  # one wrong PIN does not relock
    assert (await login(client)).status_code == 200


async def test_failures_spread_over_more_than_15_minutes_do_not_lock(client, frozen_time):
    await signup(client)
    for _ in range(4):
        await login(client, pin="0000")
    frozen_time.advance(minutes=16)
    await login(client, pin="0000")
    assert (await login(client)).status_code == 200


async def test_correct_pin_resets_the_count(client):
    await signup(client)
    for _ in range(2):
        for _ in range(4):
            assert (await login(client, pin="0000")).status_code == 401
        assert (await login(client)).status_code == 200


async def test_parallel_guesses_cannot_pass_the_limit(client):
    await signup(client)
    responses = await asyncio.gather(*(login(client, pin="0000") for _ in range(12)))
    assert sorted(r.status_code for r in responses) == [401] * 5 + [423] * 7


async def test_session_expires_after_7_days(client, db, frozen_time):
    token = (await signup(client)).json()["token"]
    [(expires_at,)] = await all_(db, "SELECT expires_at FROM sessions")
    assert (expires_at - frozen_time.now).total_seconds() == 7 * 24 * 3600
    frozen_time.advance(days=7, seconds=-1)
    assert (await client.get("/me", headers=auth(token))).status_code == 200
    frozen_time.advance(seconds=1)
    assert (await client.get("/me", headers=auth(token))).status_code == 401


@pytest.mark.parametrize(
    "headers", [{}, {"Authorization": "Bearer nope"}, {"Authorization": "Basic nope"}]
)
async def test_me_needs_a_session(client, headers):
    assert (await client.get("/me", headers=headers)).status_code == 401
    assert (await client.post("/me/heartbeat", headers=headers)).status_code == 401


async def test_heartbeat_sets_last_seen_for_the_caller_only(client, db, token, frozen_time):
    await signup(client)
    assert (await client.post("/me/heartbeat", headers=auth(token))).status_code == 204
    rows = await all_(db, "SELECT username, last_seen FROM users ORDER BY id")
    assert rows == [("tester", frozen_time.now), ("asha", None)]


async def test_dev_client_runs_in_dev_mode(dev_client):
    assert dev_client._transport.app.state.settings.dev_mode is True


def load_reset_pin():
    spec = importlib.util.spec_from_file_location("reset_pin", RESET_PIN)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


async def test_reset_pin_clears_the_lock_and_sessions(client, monkeypatch):
    old_token = (await signup(client)).json()["token"]
    for _ in range(5):
        await login(client, pin="0000")
    monkeypatch.setenv("PEBBLIN_DATABASE_URL", TEST_DSN)
    monkeypatch.setattr("getpass.getpass", lambda prompt: "567890")

    assert load_reset_pin().main(["asha"]) == 0

    assert (await client.get("/me", headers=auth(old_token))).status_code == 401
    assert (await login(client)).status_code == 401
    assert (await login(client, pin="567890")).status_code == 200


@pytest.mark.parametrize(
    "username, answers", [("nobody", ["5678", "5678"]), ("asha", ["12", "12"]), ("asha", ["5678", "8765"])]
)
async def test_reset_pin_refuses(client, db, monkeypatch, username, answers):
    await signup(client)
    before = await all_(db, "SELECT pin_hash FROM users")
    monkeypatch.setenv("PEBBLIN_DATABASE_URL", TEST_DSN)
    monkeypatch.setattr("getpass.getpass", lambda prompt, it=iter(answers): next(it))

    assert load_reset_pin().main([username]) == 1

    assert await all_(db, "SELECT pin_hash FROM users") == before
    assert await all_(db, "SELECT count(*) FROM sessions") == [(1,)]
