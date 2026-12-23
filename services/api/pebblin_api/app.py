"""The API application. It never imports `pebblin_core.llm`."""

from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from pebblin_api.entry_guards import EntryGuards
from pebblin_api.routes import auth, me
from pebblin_core.config import Settings
from pebblin_core.db import get_pool
from pebblin_core.winloop import use_selector_loop

use_selector_loop()


async def _entry_rejected(request: Request, exc: me.EntryRejected) -> JSONResponse:
    return JSONResponse({"field": exc.field, "message": exc.message}, status_code=422)


def create_app(settings: Settings) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.pool = await get_pool(settings)  # applies pending migrations
        try:
            yield
        finally:
            await app.state.pool.close()

    app = FastAPI(title="PEBBLIN", lifespan=lifespan)
    app.state.settings = settings
    app.state.guards = EntryGuards()
    app.add_exception_handler(me.EntryRejected, _entry_rejected)
    app.include_router(auth.router)
    app.include_router(me.router)
    app.include_router(me.cities_router)
    return app
