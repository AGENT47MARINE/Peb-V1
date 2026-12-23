"""Plain helpers shared by tests: `from helpers import all_`."""

import os

TEST_DSN = os.environ.get(
    "PEBBLIN_TEST_DATABASE_URL",
    "postgresql://pebblin:pebblin@127.0.0.1:5433/pebblin_test",
)


async def all_(conn, query: str, params=None) -> list[tuple]:
    return await (await conn.execute(query, params)).fetchall()
