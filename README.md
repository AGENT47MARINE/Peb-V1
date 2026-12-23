# PEBBLIN POC v2 ("Trailers first, then together")

Spec and plan: `docs/superpowers/`.

## Setup (Windows)

1. Install [uv](https://docs.astral.sh/uv/) and Docker Desktop.
2. `uv sync`
3. `Copy-Item .env.example .env`
4. `docker compose -f docker/compose.yml up -d --build db`

Code lives in `C:\dev\pebblin`, runtime data in `C:\dev\pebblin-data`. Neither belongs in OneDrive.

## Tests

`uv run pytest -m "not models" -v`

Database tests are skipped while nothing listens on `127.0.0.1:5432`.
