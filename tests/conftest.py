import itertools
import socket
from contextlib import asynccontextmanager

import httpx
import psycopg
import pytest
from pgvector.psycopg import register_vector_async
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from helpers import TEST_DSN, all_
from pebblin_core.config import Settings
from pebblin_core.db import get_pool, migrate
from pebblin_core.winloop import use_selector_loop

use_selector_loop()


def _skip_if_refused(dsn: str) -> None:
    """Skip only when nothing listens. Every other failure is left to fail the test."""
    info = conninfo_to_dict(dsn)
    address = (info.get("host", "127.0.0.1"), int(info.get("port", 5432)))
    try:
        # Windows takes about 2 s to report a refusal, so the timeout must be longer.
        socket.create_connection(address, timeout=5).close()
    except ConnectionRefusedError:
        pytest.skip("database not reachable")


async def _create_database_if_missing(dsn: str) -> None:
    name = conninfo_to_dict(dsn)["dbname"]
    maintenance = make_conninfo(dsn, dbname="postgres")
    async with await psycopg.AsyncConnection.connect(maintenance, autocommit=True) as conn:
        if not await all_(conn, "SELECT 1 FROM pg_database WHERE datname = %s", (name,)):
            await conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))


async def truncate_all(conn) -> None:
    """Empty every application table. spatial_ref_sys belongs to PostGIS."""
    rows = await all_(
        conn,
        "SELECT tablename FROM pg_tables WHERE schemaname = 'public' "
        "AND tablename NOT IN ('schema_migrations', 'spatial_ref_sys')",
    )
    tables = sql.SQL(", ").join(sql.Identifier(name) for (name,) in rows)
    await conn.execute(sql.SQL("TRUNCATE {} RESTART IDENTITY CASCADE").format(tables))


@pytest.fixture
async def raw_conn():
    _skip_if_refused(TEST_DSN)
    await _create_database_if_missing(TEST_DSN)
    async with await psycopg.AsyncConnection.connect(TEST_DSN, autocommit=True) as conn:
        yield conn


@pytest.fixture
async def db(raw_conn):
    """A migrated, empty database on an autocommit connection."""
    await migrate(raw_conn)
    await register_vector_async(raw_conn)
    await truncate_all(raw_conn)
    yield raw_conn


@pytest.fixture
def make_users(db):
    """`await make_users(2, ai_mode="scout")` inserts users and returns their ids.

    Keyword arguments are `users` columns, applied to every user made by that call.
    """
    numbers = itertools.count(1)

    async def make(n: int = 1, **columns) -> list[int]:
        ids = []
        for _ in range(n):
            i = next(numbers)
            row = {"username": f"user{i}", "pin_hash": "x", "first_name": f"User {i}", **columns}
            query = sql.SQL("INSERT INTO users ({}) VALUES ({}) RETURNING id").format(
                sql.SQL(", ").join(map(sql.Identifier, row)),
                sql.SQL(", ").join(sql.Placeholder() * len(row)),
            )
            ids.append((await all_(db, query, list(row.values())))[0][0])
        return ids

    return make


@pytest.fixture
async def pool(db):
    """A pool on the same migrated, emptied database as `db`."""
    pool = await get_pool(Settings(_env_file=None, database_url=TEST_DSN))
    try:
        yield pool
    finally:
        await pool.close()


@pytest.fixture
def settings() -> Settings:
    """Settings from defaults and `PEBBLIN_*` variables only, so a local `.env` cannot sway a test."""
    return Settings(_env_file=None)


@asynccontextmanager
async def _running_app(**overrides):
    """The API on the test database. httpx does not run lifespan, so it is run here."""
    from pebblin_api.app import create_app

    # No test loads the CPU models: API tests stand in for them.
    app = create_app(
        Settings(_env_file=None, database_url=TEST_DSN, **overrides), warm_models=False
    )
    async with app.router.lifespan_context(app):
        yield app


async def _fail_on_private_keys(response) -> None:
    """Every JSON response an API test receives must pass the privacy check."""
    from pebblin_api.privacy import assert_no_private

    if response.headers.get("content-type", "").startswith("application/json"):
        if await response.aread():  # a 204 has the content type but no body
            assert_no_private(response.json())


def _client_for(app):
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
        event_hooks={"response": [_fail_on_private_keys]},
    )


@pytest.fixture
async def app(db):
    async with _running_app(dev_mode=False) as app:
        yield app


@pytest.fixture
async def client(app):
    async with _client_for(app) as client:
        yield client


@pytest.fixture
async def token(client):
    """The session token of a signed-up user."""
    response = await client.post("/auth/signup", json={"username": "tester", "pin": "4321"})
    return response.raise_for_status().json()["token"]


@pytest.fixture
async def dev_client(db):
    """A client of an API running with `dev_mode` on."""
    async with _running_app(dev_mode=True) as app, _client_for(app) as client:
        yield client
