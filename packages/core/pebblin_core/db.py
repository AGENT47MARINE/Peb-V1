from pathlib import Path

from pgvector.psycopg import register_vector_async
from psycopg import AsyncConnection
from psycopg.rows import tuple_row
from psycopg_pool import AsyncConnectionPool

from pebblin_core.config import Settings

MIGRATIONS_DIR = Path(__file__).resolve().parents[3] / "db" / "migrations"
POOL_SIZE = 16
"""Enough for every open stream's short reads and a burst of requests (final review C-I2)."""
_MIGRATION_LOCK = 0x9EBB11  # any constant; stops the API and the worker migrating at once


async def migrate(conn: AsyncConnection) -> list[str]:
    """Apply the migrations not yet recorded, all in one transaction. Returns their names."""
    applied = []
    async with conn.transaction(), conn.cursor(row_factory=tuple_row) as cur:
        await cur.execute("SELECT pg_advisory_xact_lock(%s)", (_MIGRATION_LOCK,))
        await cur.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations "
            "(name text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())"
        )
        await cur.execute("SELECT name FROM schema_migrations")
        done = {name for (name,) in await cur.fetchall()}
        for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
            if path.name in done:
                continue
            await cur.execute(path.read_text(encoding="utf-8"))
            await cur.execute("INSERT INTO schema_migrations (name) VALUES (%s)", (path.name,))
            applied.append(path.name)
    return applied


async def _register_types(conn: AsyncConnection) -> None:
    await register_vector_async(conn)
    await conn.commit()  # the pool discards a connection left inside a transaction


async def get_pool(settings: Settings) -> AsyncConnectionPool:
    """Migrate, then open a pool whose connections understand pgvector."""
    # The vector type must exist before a pooled connection can register it.
    async with await AsyncConnection.connect(settings.database_url, autocommit=True) as conn:
        await migrate(conn)
    pool = AsyncConnectionPool(
        settings.database_url, max_size=POOL_SIZE, configure=_register_types, open=False
    )
    await pool.open(wait=True)
    return pool
