"""The API application. It never imports `pebblin_core.llm`."""

import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from pebblin_api.entry_guards import EntryGuards
from pebblin_api.hub import EventHub
from pebblin_api.limits import UploadLimit
from pebblin_api.routes import auth, dates, dev, drops, events, me, photos, practice, premiere
from pebblin_api.routes import chats, reports
from pebblin_core.config import Settings
from pebblin_core.db import get_pool
from pebblin_core.models import force_offline
from pebblin_core.photos.cpu_models import NsfwClassifier
from pebblin_core.photos.store import limit_pillow
from pebblin_core.winloop import use_selector_loop

log = logging.getLogger(__name__)

use_selector_loop()


async def _entry_rejected(request: Request, exc: me.EntryRejected) -> JSONResponse:
    return JSONResponse({"field": exc.field, "message": exc.message}, status_code=422)


async def _invalid(request: Request, exc: RequestValidationError) -> JSONResponse:
    """FastAPI's 422 without `input` and `ctx`, which echo what was typed: a PIN, say, or a
    text the entry checks have not seen. The messages name the rule, never the value. An
    unknown field's name is typed text as well, so its `loc` stops at what holds it."""
    errors = [
        {
            "type": error["type"],
            "loc": error["loc"][:-1] if error["type"] == "extra_forbidden" else error["loc"],
            "msg": error["msg"],
        }
        for error in exc.errors()
    ]
    return JSONResponse({"detail": errors}, status_code=422)


async def _warm(app: FastAPI) -> None:
    """Load the CPU models before the first request: a request that loaded them would hold
    its pooled connection, and every other checked request its own, for the whole load
    (final review C-I2). Off the event loop."""
    for name, load in (("entry guards", app.state.guards.warm), ("nsfw", app.state.nsfw.warm)):
        try:
            await asyncio.to_thread(load)
        except Exception:  # as before, the first request that needs it loads it, or fails
            log.exception("could not load the %s models at start", name)


def create_app(settings: Settings, *, warm_models: bool = True) -> FastAPI:
    """The API. `warm_models` loads the CPU models as it starts; tests turn it off."""
    # Offline before anything that loads a model, for a uvicorn started without
    # `pebblin_api.main.run` too. It sets defaults only, so a second call changes nothing.
    force_offline(settings.data_dir)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if warm_models:
            await _warm(app)
        app.state.pool = await get_pool(settings)  # applies pending migrations
        app.state.hub = EventHub(settings.database_url)  # the one LISTEN connection
        await app.state.hub.start()
        try:
            yield
        finally:
            await app.state.hub.stop()
            await app.state.pool.close()

    app = FastAPI(title="PEBBLIN", lifespan=lifespan)
    app.state.settings = settings
    app.state.guards = EntryGuards()
    app.add_exception_handler(me.EntryRejected, _entry_rejected)
    app.add_exception_handler(RequestValidationError, _invalid)
    limit_pillow(settings.max_photo_pixels)
    app.state.nsfw = NsfwClassifier(settings.data_dir / "models" / "hub")  # warmed at start
    app.add_middleware(UploadLimit)
    app.include_router(auth.router)
    app.include_router(me.router)
    app.include_router(me.cities_router)
    app.include_router(photos.router)
    app.include_router(dates.router)
    app.include_router(events.router)
    app.include_router(practice.router)
    app.include_router(chats.router)
    app.include_router(reports.router)
    app.include_router(premiere.router)
    app.include_router(drops.router)
    if settings.dev_mode:  # otherwise every /dev path is a 404
        app.include_router(dev.router)
    return app
