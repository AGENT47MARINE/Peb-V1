import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo

from helpers import TEST_DSN


@pytest.fixture
async def fresh_dsn(raw_conn):
    """A newly created, never-migrated database, dropped afterwards."""
    name = sql.Identifier(f"{raw_conn.info.dbname}_migrate")
    drop = sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(name)
    await raw_conn.execute(drop)
    await raw_conn.execute(sql.SQL("CREATE DATABASE {}").format(name))
    yield make_conninfo(TEST_DSN, dbname=f"{raw_conn.info.dbname}_migrate")
    await raw_conn.execute(drop)
