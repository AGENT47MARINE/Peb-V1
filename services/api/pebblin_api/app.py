"""The API application. It never imports `pebblin_core.llm`."""

from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from pebblin_api.entry_guards import EntryGuards
from pebblin_api.hub import EventHub
from pebblin_api.limits import UploadLimit
from pebblin_api.routes import auth, dates, dev, drops, events, me, photos, practice, premiere
from pebblin_api.routes import chats, reports
from pebblin_core.config import Settings
from pebblin_core.db import get_pool
from pebblin_core.photos.cpu_models import NsfwClassifier
from pebblin_core.photos.store import limit_pillow
from pebblin_core.winloop import use_selector_loop

use_selector_loop()


async def _entry_rejected(request: Request, exc: me.EntryRejected) -> JSONResponse:
    return JSONResponse({"field": exc.field, "message": exc.message}, status_code=422)


def create_app(settings: Settings) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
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
    limit_pillow(settings.max_photo_pixels)
    app.state.nsfw = NsfwClassifier(settings.data_dir / "models" / "hub")  # loads on first use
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
