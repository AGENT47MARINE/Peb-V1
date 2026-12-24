from datetime import datetime, timedelta, timezone
from pathlib import Path

import psycopg
import pytest
from psycopg.errors import UniqueViolation

from helpers import all_
from pebblin_core.config import Settings
from pebblin_core.db import MIGRATIONS_DIR, get_pool, migrate


def test_settings_defaults(monkeypatch):
    for name in Settings.model_fields:
        monkeypatch.delenv(f"PEBBLIN_{name.upper()}", raising=False)
    s = Settings(_env_file=None)
    assert s.database_url == "postgresql://pebblin:pebblin@127.0.0.1:5433/pebblin"
    assert s.test_database_url == "postgresql://pebblin:pebblin@127.0.0.1:5433/pebblin_test"
    assert s.data_dir == Path("C:/dev/pebblin-data")
    assert s.ollama_url == "http://localhost:11434"
    assert s.model_agent and s.model_editor and s.model_vlm
    assert (s.h3_resolution, s.dev_mode, s.synthetic_mode) == (7, False, "demo")
    assert (s.drop_hour, s.drop_prep_hours) == (21, 2)
    assert s.city_center == (19.0760, 72.8777) and s.city_radius_km == 15  # Mumbai
    assert (s.premiere_line_seconds, s.invite_seconds, s.p50_turn_seconds) == (3.5, 60, 5.6)


def test_settings_read_prefixed_env_and_env_file(monkeypatch, tmp_path):
    monkeypatch.setenv("PEBBLIN_DEV_MODE", "true")
    env_file = tmp_path / ".env"
    env_file.write_text("PEBBLIN_DROP_HOUR=20\nHF_HOME=C:/somewhere\n")
    s = Settings(_env_file=env_file)
    assert s.dev_mode is True and s.drop_hour == 20


async def test_migrate_idempotent(fresh_dsn):
    async with await psycopg.AsyncConnection.connect(fresh_dsn) as conn:
        assert await migrate(conn) == [
            "0001_init.sql", "0002_birth_date.sql", "0003_premiere_retry.sql",
            "0004_premiere_finishes.sql", "0005_report_recap.sql",
            "0006_card_builds_index.sql",
        ]
    # A new connection sees the first run only if it was committed.
    async with await psycopg.AsyncConnection.connect(fresh_dsn, autocommit=True) as conn:
        assert await migrate(conn) == []


async def test_birth_date_migration_applies_on_top_of_0001(fresh_dsn):
    async with await psycopg.AsyncConnection.connect(fresh_dsn, autocommit=True) as conn:
        await conn.execute((MIGRATIONS_DIR / "0001_init.sql").read_text(encoding="utf-8"))
        await conn.execute(
            "CREATE TABLE schema_migrations "
            "(name text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())"
        )
        await conn.execute("INSERT INTO schema_migrations (name) VALUES ('0001_init.sql')")
        await conn.execute("INSERT INTO users (username, pin_hash) VALUES ('old', 'x')")

        assert "0002_birth_date.sql" in await migrate(conn)

        assert await all_(conn, "SELECT birth_date, birth_year FROM users") == [(None, None)]
        await conn.execute("UPDATE users SET birth_date = '2008-02-29'")
        assert await all_(conn, "SELECT birth_year FROM users") == [(2008,)]
        with pytest.raises(psycopg.errors.GeneratedAlways):
            await conn.execute("UPDATE users SET birth_year = 1990")


async def test_get_pool_works_on_fresh_database(fresh_dsn):
    pool = await get_pool(Settings(_env_file=None, database_url=fresh_dsn))
    try:
        async with pool.connection() as conn:
            [(vector,)] = await all_(conn, "SELECT '[1,2,3]'::vector")
            assert vector.to_list() == [1.0, 2.0, 3.0]
    finally:
        await pool.close()


async def test_private_columns_only_where_expected(db):
    rows = await all_(db, "SELECT table_name, column_name FROM information_schema.columns WHERE column_name IN ('inner_thought','signals')")
    assert set(rows) == {("date_turns", "inner_thought"), ("trailers", "signals"), ("premiere_reviews", "signals")}


async def _date(db, a, b, kind="short", status="queued", chat_id=None) -> int:
    rows = await all_(
        db,
        "INSERT INTO dates (kind, user_a, user_b, scenario_id, spec, status, chat_id) "
        "VALUES (%s, %s, %s, 'first_hello', '{}', %s, %s) RETURNING id",
        (kind, a, b, status, chat_id),
    )
    return rows[0][0]


@pytest.mark.parametrize("status", ["queued", "running", "done"])
async def test_one_short_date_per_pair(db, make_users, status):
    a, b = await make_users(2)
    await _date(db, a, b, status=status)
    with pytest.raises(UniqueViolation):
        await _date(db, b, a)


async def test_short_date_rule_spares_dead_and_other_kinds(db, make_users):
    a, b = await make_users(2)
    await _date(db, a, b, status="failed")
    await _date(db, a, b, status="aborted")
    await _date(db, a, b, kind="practice")
    await _date(db, a, b)


async def _chat(db, a, b) -> int:
    [(match_id,)] = await all_(db, "INSERT INTO matches (user_a, user_b, status) VALUES (%s, %s, 'open') RETURNING id", (a, b))
    [(chat_id,)] = await all_(db, "INSERT INTO chats (match_id, status) VALUES (%s, 'open') RETURNING id", (match_id,))
    return chat_id


async def test_one_match_per_pair_and_one_premiere_per_chat(db, make_users):
    a, b = await make_users(2)
    chat = await _chat(db, a, b)
    with pytest.raises(UniqueViolation):
        await _chat(db, b, a)
    await _date(db, a, b, kind="premiere", chat_id=chat)
    with pytest.raises(UniqueViolation):
        await _date(db, a, b, kind="premiere", chat_id=chat)


async def _item(db, user, target, status) -> None:
    await db.execute(
        "INSERT INTO drop_items (user_id, target_id, status, expires_at) VALUES (%s, %s, %s, %s)",
        (user, target, status, datetime.now(timezone.utc) + timedelta(days=7)),
    )


@pytest.mark.parametrize("status", ["preparing", "plain", "trailer"])
async def test_one_open_drop_item_per_pair(db, make_users, status):
    a, b = await make_users(2)
    await _item(db, a, b, status)
    with pytest.raises(UniqueViolation):
        await _item(db, a, b, "plain")
    await _item(db, b, a, "plain")  # the mirror item is a different row


async def test_closed_drop_items_do_not_block_a_new_one(db, make_users):
    a, b = await make_users(2)
    for status in ("acted", "expired", "withdrawn", "plain"):
        await _item(db, a, b, status)


async def test_amendment_a4_columns(db):
    rows = await all_(
        db,
        "SELECT table_name, column_name, is_nullable, column_default FROM information_schema.columns "
        "WHERE (table_name, column_name) IN (('dates','spec'), ('date_turns','withheld_input'), "
        "('premiere_sessions','invited_at'), ('drop_items','date_id'))",
    )
    assert set(rows) == {
        ("dates", "spec", "NO", None),
        ("date_turns", "withheld_input", "NO", "false"),
        ("premiere_sessions", "invited_at", "NO", "now()"),
        ("drop_items", "date_id", "YES", None),
    }


async def test_deleting_a_user_removes_their_rows(db, make_users):
    a, b = await make_users(2)
    chat = await _chat(db, a, b)
    date = await _date(db, a, b, kind="premiere", chat_id=chat)
    await db.execute("INSERT INTO date_turns (date_id, idx, speaker, response) VALUES (%s, 0, 'a', 'hi')", (date,))
    await _item(db, b, a, "plain")
    await db.execute("DELETE FROM users WHERE id = %s", (a,))
    for table in ("matches", "chats", "dates", "date_turns", "drop_items"):
        assert await all_(db, f"SELECT 1 FROM {table}") == [], table
