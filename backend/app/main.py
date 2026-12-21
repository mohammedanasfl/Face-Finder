"""The FastAPI application: this is where everything is connected.

Run it locally with `make dev`, then open http://localhost:8000/docs for the
interactive API documentation.
"""

import asyncio
import logging
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from redis.asyncio import Redis

from app import health
from app.auth.router import router as auth_router
from app.common.errors import install_error_handlers
from app.config import get_settings
from app.database import engine
from app.events.router import public_router as public_events_router
from app.events.router import router as events_router
from app.faces.engine import load_engine
from app.faces.runner import FaceRunner
from app.faces.vector_store import ensure_collection, make_client
from app.imports.router import router as imports_router
from app.photos import storage
from app.photos.router import router as photos_router
from app.search.router import router as search_router

log = logging.getLogger("facefind")
API_PREFIX = "/api/v1"


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Runs once at startup (before `yield`) and once at shutdown (after it)."""
    settings = get_settings()
    app.state.redis = Redis.from_url(settings.redis_url, decode_responses=True)
    app.state.qdrant = make_client(settings)
    # Loading the face model takes a few seconds and ~500 MB of memory: do it once.
    log.info("loading the %s face engine", settings.face_engine)
    app.state.faces = FaceRunner(
        load_engine(settings),
        settings.max_image_side_px,
        parallel=settings.search_concurrency,
        max_waiting=settings.search_concurrency * 4,
    )
    try:
        await asyncio.to_thread(storage.ensure_bucket)
        await ensure_collection(app.state.qdrant, settings.qdrant_collection)
    except Exception as exc:  # the API can still start; /health/ready will report it
        log.warning("Could not prepare storage or Qdrant at startup: %s", exc)
    yield
    app.state.faces.close()
    await app.state.qdrant.close()
    await app.state.redis.aclose()
    await engine.dispose()


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title="FaceFind API",
        version="2.0.0",
        description="Find every event photo you appear in, from one selfie.",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_methods=["GET", "POST", "PATCH", "DELETE"],
        allow_headers=["Authorization", "Content-Type", "Idempotency-Key"],
        expose_headers=["Idempotent-Replayed", "Retry-After", "X-Request-ID"],
    )

    @app.middleware("http")
    async def request_id_and_timing(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        """Give every request an id (kept if the client sent one) and log how long it took.

        The id is returned in X-Request-ID, so an error a user reports can be matched
        to its log line.
        """
        request_id = request.headers.get("X-Request-ID") or uuid.uuid4().hex
        started = time.perf_counter()
        response = await call_next(request)
        response.headers["X-Request-ID"] = request_id
        log.info(
            "%s %s -> %s in %.1f ms [%s]",
            request.method,
            request.url.path,
            response.status_code,
            (time.perf_counter() - started) * 1000,
            request_id,
        )
        return response

    install_error_handlers(app)

    for router in (
        auth_router,
        events_router,
        public_events_router,
        photos_router,
        imports_router,
        search_router,
    ):
        app.include_router(router, prefix=API_PREFIX)
    app.include_router(health.router)
    return app


logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)  # one line per Qdrant call is noise
app = create_app()
