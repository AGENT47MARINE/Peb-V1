import os
import socket

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict

from pebblin_core.winloop import use_selector_loop

use_selector_loop()

TEST_DSN = os.environ.get(
    "PEBBLIN_TEST_DATABASE_URL",
    "postgresql://pebblin:pebblin@127.0.0.1:5433/pebblin_test",
)


def _skip_if_refused(dsn: str) -> None:
    """Skip only when nothing listens. Every other failure is left to fail the test."""
    info = conninfo_to_dict(dsn)
    address = (info.get("host", "127.0.0.1"), int(info.get("port", 5432)))
    try:
        # Windows takes about 2 s to report a refusal, so the timeout must be longer.
        socket.create_connection(address, timeout=5).close()
    except ConnectionRefusedError:
        pytest.skip("database not reachable")


@pytest.fixture
async def raw_conn():
    _skip_if_refused(TEST_DSN)
    async with await psycopg.AsyncConnection.connect(TEST_DSN, autocommit=True) as conn:
        yield conn
