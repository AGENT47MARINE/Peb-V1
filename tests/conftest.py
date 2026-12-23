import os

import psycopg
import pytest

from pebblin_core.winloop import use_selector_loop

use_selector_loop()

TEST_DSN = os.environ.get(
    "PEBBLIN_TEST_DATABASE_URL",
    "postgresql://pebblin:pebblin@127.0.0.1:5432/pebblin_test",
)


@pytest.fixture
async def raw_conn():
    try:
        conn = await psycopg.AsyncConnection.connect(TEST_DSN, autocommit=True, connect_timeout=3)
    except psycopg.OperationalError as exc:
        # Also covers another Postgres holding the port and rejecting our login.
        # The cause stays in the reason (`pytest -rs`).
        pytest.skip(f"database not reachable: {exc}")
    async with conn:
        yield conn
