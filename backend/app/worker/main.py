"""The background worker:  make worker   (or: python -m app.worker)

It runs three loops side by side:
  * photos:      claim queued photos and process a few at a time;
  * imports:     run Drive imports, one at a time;
  * maintenance: cleanup every minute.

How does it know there is new work without asking the database every second?
Postgres LISTEN/NOTIFY. The API runs `pg_notify('photos_queued', ...)` when photos
are queued; this worker LISTENs on a dedicated connection and wakes up at once.
NOTIFY is not stored, so a worker that was down misses it: that's why each loop
also checks every 30 seconds anyway (the "poll interval").

You can run several workers (on several machines, even). SKIP LOCKED makes sure
they never take the same job.
"""

import asyncio
import contextlib
import logging
import signal

import asyncpg
import httpx
from redis.asyncio import Redis
from sqlalchemy import make_url

from app.config import get_settings
from app.database import engine
from app.faces.engine import load_engine
from app.faces.runner import FaceRunner
from app.faces.vector_store import ensure_collection, make_client
from app.imports.service import IMPORTS_QUEUED_CHANNEL
from app.photos.service import PHOTOS_QUEUED_CHANNEL
from app.worker.context import WorkerContext
from app.worker.import_jobs import claim_import, run_import
from app.worker.maintenance import run_maintenance
from app.worker.photo_jobs import claim_photos, process_photo

log = logging.getLogger("facefind.worker")


class Worker:
    def __init__(self, ctx: WorkerContext) -> None:
        self.ctx = ctx
        self.stopping = asyncio.Event()
        self.photos_wake = asyncio.Event()
        self.imports_wake = asyncio.Event()
        self.in_progress: set[asyncio.Task[None]] = set()

    async def sleep_until(self, wake: asyncio.Event, seconds: float) -> None:
        """Wait until `wake` is set, the worker is stopping, or `seconds` pass."""
        waiters = [asyncio.create_task(wake.wait()), asyncio.create_task(self.stopping.wait())]
        await asyncio.wait(waiters, timeout=seconds, return_when=asyncio.FIRST_COMPLETED)
        for waiter in waiters:
            waiter.cancel()

    async def pause(self, seconds: float) -> None:
        """Sleep, but wake up early if the worker is stopping."""
        await self.sleep_until(asyncio.Event(), seconds)

    async def photos_loop(self) -> None:
        poll = self.ctx.settings.worker_poll_interval_s
        while not self.stopping.is_set():
            # Clear BEFORE checking the database: a NOTIFY that arrives while we
            # check sets the flag again, so it can't be missed.
            self.photos_wake.clear()
            free_slots = self.ctx.settings.worker_concurrency - len(self.in_progress)
            jobs = []
            if free_slots > 0:
                try:
                    jobs = await claim_photos(self.ctx, free_slots)
                except Exception:
                    log.exception("could not claim photos; retrying soon")
            for job in jobs:
                task = asyncio.create_task(process_photo(self.ctx, job))
                self.in_progress.add(task)
                task.add_done_callback(self._photo_done)
            if not jobs or len(self.in_progress) >= self.ctx.settings.worker_concurrency:
                await self.sleep_until(self.photos_wake, poll)

    def _photo_done(self, task: asyncio.Task[None]) -> None:
        self.in_progress.discard(task)
        self.photos_wake.set()  # a slot is free: look for more work

    async def imports_loop(self) -> None:
        poll = self.ctx.settings.worker_poll_interval_s
        async with httpx.AsyncClient(timeout=httpx.Timeout(30, connect=10)) as http:
            while not self.stopping.is_set():
                self.imports_wake.clear()
                try:
                    job = await claim_import(self.ctx)
                except Exception:
                    log.exception("could not claim an import; retrying soon")
                    job = None
                if job is None:
                    await self.sleep_until(self.imports_wake, poll)
                else:
                    await run_import(self.ctx, job, http)

    async def maintenance_loop(self) -> None:
        while not self.stopping.is_set():
            try:
                await run_maintenance(self.ctx)
            except Exception:
                log.exception("maintenance failed; will try again")
            await self.pause(self.ctx.settings.maintenance_interval_s)

    async def listen_loop(self) -> None:
        """Keep a LISTEN connection open; reconnect if it drops."""
        url = make_url(self.ctx.settings.database_url).set(drivername="postgresql")
        dsn = url.render_as_string(hide_password=False)
        wake_for = {
            PHOTOS_QUEUED_CHANNEL: self.photos_wake,
            IMPORTS_QUEUED_CHANNEL: self.imports_wake,
        }
        while not self.stopping.is_set():
            connection = None
            try:
                connection = await asyncpg.connect(dsn)
                for channel, wake in wake_for.items():
                    await connection.add_listener(channel, lambda *_, wake=wake: wake.set())
                    wake.set()  # catch up on anything missed while disconnected
                log.info("listening for new work")
                while not self.stopping.is_set():
                    await connection.execute("SELECT 1")  # notices a dropped connection
                    await self.pause(30)
            except (OSError, asyncpg.PostgresError) as exc:
                log.warning("LISTEN connection lost (%s); reconnecting in 5 s", exc)
                await self.pause(5)
            finally:
                if connection is not None:
                    await connection.close()

    async def run(self) -> None:
        loops = [
            asyncio.create_task(self.listen_loop()),
            asyncio.create_task(self.photos_loop()),
            asyncio.create_task(self.imports_loop()),
            asyncio.create_task(self.maintenance_loop()),
        ]
        await self.stopping.wait()
        log.info("stopping: finishing %d photo(s) in progress", len(self.in_progress))
        # Give running photos a chance to finish. Anything still unfinished keeps
        # its lease, and another worker retries it when the lease runs out.
        if self.in_progress:
            await asyncio.wait(self.in_progress, timeout=30)
        for task in loops:
            task.cancel()
        await asyncio.gather(*loops, return_exceptions=True)


async def main() -> None:
    settings = get_settings()
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)

    log.info("loading the %s face engine", settings.face_engine)
    faces = FaceRunner(
        load_engine(settings), settings.max_image_side_px, parallel=settings.worker_concurrency
    )
    qdrant = make_client(settings)
    await ensure_collection(qdrant, settings.qdrant_collection)
    redis = Redis.from_url(settings.redis_url, decode_responses=True)
    worker = Worker(WorkerContext(settings=settings, faces=faces, qdrant=qdrant, redis=redis))

    # Docker sends SIGTERM to stop a container; Ctrl+C sends SIGINT.
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        with contextlib.suppress(NotImplementedError):  # not available on Windows
            loop.add_signal_handler(sig, worker.stopping.set)

    log.info("worker started (%d photos at a time)", settings.worker_concurrency)
    try:
        await worker.run()
    finally:
        faces.close()
        await qdrant.close()
        await redis.aclose()
        await engine.dispose()
        log.info("worker stopped")
