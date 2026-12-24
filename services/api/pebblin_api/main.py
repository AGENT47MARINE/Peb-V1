"""The API process: `uv run python -m pebblin_api.main [--host H] [--port P]`.

uvicorn's command line may choose Windows' Proactor loop, which async psycopg cannot
use, so the server is run here on a loop we choose.
"""

import argparse
import asyncio

import uvicorn
from psycopg import AsyncConnection

from pebblin_api.app import create_app
from pebblin_core.config import Settings
from pebblin_core.db import migrate
from pebblin_core.models import force_offline
from pebblin_core.winloop import use_selector_loop


async def _migrate(settings: Settings) -> None:
    async with await AsyncConnection.connect(settings.database_url, autocommit=True) as conn:
        applied = await migrate(conn)
    print("migrations applied:", ", ".join(applied) or "none")


def run(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="pebblin_api.main")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--migrate-only", action="store_true", help="apply migrations and exit")
    args = parser.parse_args(argv)

    settings = Settings()
    # First: the app loads its CPU models after this, and they must never reach the Hub.
    force_offline(settings.data_dir)
    use_selector_loop()
    if args.migrate_only:
        asyncio.run(_migrate(settings))
        return
    server = uvicorn.Server(uvicorn.Config(create_app(settings), host=args.host, port=args.port))
    try:
        asyncio.run(server.serve())
    except KeyboardInterrupt:
        pass  # uvicorn has already shut down cleanly


if __name__ == "__main__":
    run()
