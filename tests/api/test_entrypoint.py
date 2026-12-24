import os
import socket
import subprocess
import sys
import time

import httpx

from helpers import TEST_DSN


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def test_entrypoint_serves_on_a_loop_psycopg_accepts(db):
    """The real process: uvicorn's own loop choice would break async psycopg on Windows."""
    port = free_port()
    server = subprocess.Popen(
        [sys.executable, "-m", "pebblin_api.main", "--port", str(port)],
        env={**os.environ, "PEBBLIN_DATABASE_URL": TEST_DSN},
    )
    try:
        deadline = time.monotonic() + 240  # it loads three models first, on a busy machine
        while True:
            assert server.poll() is None, "the API exited"
            try:
                response = httpx.post(
                    f"http://127.0.0.1:{port}/auth/signup",
                    json={"username": "asha", "pin": "1234"},
                    timeout=10,
                )
                break
            except httpx.ConnectError:
                assert time.monotonic() < deadline, "the API did not start"
                time.sleep(0.2)
        assert response.status_code == 201
    finally:
        server.terminate()
        server.wait(timeout=10)
