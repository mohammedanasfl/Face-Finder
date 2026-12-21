"""Cleanup jobs the worker runs every minute or so.

Only one worker should run them at a time. Instead of a separate scheduler, we
use a Postgres *advisory lock*: a named lock that protects no row, just an idea
("maintenance is running"). pg_try_advisory_lock returns false straight away if
another worker holds it, so the others simply skip their turn.
"""

import asyncio
import logging
import uuid
from datetime import timedelta

from sqlalchemy import case, delete, func, or_, select, text, update

from app.common.idempotency import delete_expired_keys
from app.database import SessionFactory, engine
from app.events.models import Event, EventStatus, GuestSession
from app.faces.vector_store import delete_event_faces
from app.imports.models import ImportJob, ImportStatus
from app.imports.service import IMPORTS_QUEUED_CHANNEL
from app.photos import storage
from app.photos.models import Photo, PhotoStatus
from app.photos.service import PHOTOS_QUEUED_CHANNEL
from app.worker.context import WorkerContext

log = logging.getLogger(__name__)

MAINTENANCE_LOCK_ID = 7_340_001  # any number, as long as nothing else uses it
EXPIRED_LEASE_ERROR = "The worker stopped while processing; retried automatically"


async def run_maintenance(ctx: WorkerContext) -> None:
    async with engine.connect() as lock_connection:
        got_lock = await lock_connection.scalar(
            select(func.pg_try_advisory_lock(MAINTENANCE_LOCK_ID))
        )
        await lock_connection.commit()
        if not got_lock:
            return
        try:
            await requeue_expired_leases(ctx)
            await delete_due_events(ctx)
            await delete_abandoned_uploads(ctx)
            async with SessionFactory() as session:
                keys = await delete_expired_keys(session)
                guests = (
                    await session.scalars(
                        delete(GuestSession)
                        .where(GuestSession.expires_at < func.now() - timedelta(days=30))
                        .returning(GuestSession.id)
                    )
                ).all()
                await session.commit()
            if keys or guests:
                log.info("removed %d idempotency keys, %d old guest sessions", keys, len(guests))
        finally:
            await lock_connection.execute(select(func.pg_advisory_unlock(MAINTENANCE_LOCK_ID)))
            await lock_connection.commit()


async def requeue_expired_leases(ctx: WorkerContext) -> None:
    """Jobs whose worker vanished (crash, restart): queue them again, or give up."""
    max_attempts = ctx.settings.max_attempts
    async with SessionFactory() as session:
        photos = await session.execute(
            update(Photo)
            .where(Photo.status == PhotoStatus.PROCESSING, Photo.lease_until < func.now())
            .values(
                status=case(
                    (Photo.attempts >= max_attempts, PhotoStatus.FAILED.value),
                    else_=PhotoStatus.QUEUED.value,
                ),
                lease_until=None,
                last_error=EXPIRED_LEASE_ERROR,
            )
            .returning(Photo.id)
        )
        imports = await session.execute(
            update(ImportJob)
            .where(ImportJob.status == ImportStatus.RUNNING, ImportJob.lease_until < func.now())
            .values(
                status=case(
                    (ImportJob.attempts >= max_attempts, ImportStatus.FAILED.value),
                    else_=ImportStatus.QUEUED.value,
                ),
                lease_until=None,
                last_error=EXPIRED_LEASE_ERROR,
            )
            .returning(ImportJob.id)
        )
        photo_count, import_count = len(photos.all()), len(imports.all())
        if photo_count or import_count:
            # Wake the workers (including this one) to pick the jobs up again.
            for channel in (PHOTOS_QUEUED_CHANNEL, IMPORTS_QUEUED_CHANNEL):
                await session.execute(text("SELECT pg_notify(:channel, '')"), {"channel": channel})
        await session.commit()
    if photo_count or import_count:
        log.warning(
            "requeued %d photo(s) and %d import(s) with expired leases", photo_count, import_count
        )


async def delete_due_events(ctx: WorkerContext, batch: int = 5) -> None:
    """Delete archived events, and events past their delete_after date.

    Order matters: first the copies elsewhere (Qdrant vectors, photo files), then the
    Postgres rows. If we crash halfway, the event row still exists, so the next run
    simply tries again: every step is safe to repeat.
    """
    async with SessionFactory() as session:
        due = list(
            await session.scalars(
                select(Event.id)
                .where(
                    or_(
                        Event.status == EventStatus.ARCHIVED,
                        Event.delete_after < func.current_date(),
                    )
                )
                .limit(batch)
            )
        )
    for event_id in due:
        await delete_event(ctx, event_id)


async def delete_event(ctx: WorkerContext, event_id: uuid.UUID) -> None:
    await delete_event_faces(ctx.qdrant, ctx.settings.qdrant_collection, event_id)
    async with SessionFactory() as session:
        keys = list(
            await session.scalars(select(Photo.storage_key).where(Photo.event_id == event_id))
        )
    thumbnails = [storage.thumbnail_key(key) for key in keys]
    await asyncio.to_thread(storage.delete_objects, keys + thumbnails)
    async with SessionFactory() as session:
        # ON DELETE CASCADE removes the event's photos, faces, guest sessions and imports.
        await session.execute(delete(Event).where(Event.id == event_id))
        await session.commit()
    log.info("deleted event %s with %d photo(s)", event_id, len(keys))


async def delete_abandoned_uploads(ctx: WorkerContext, batch: int = 500) -> None:
    """Photos whose upload was started but never completed (browser closed...)."""
    cutoff = func.now() - timedelta(hours=ctx.settings.abandoned_upload_after_h)
    async with SessionFactory() as session:
        removed = (
            (
                await session.execute(
                    delete(Photo)
                    .where(
                        Photo.id.in_(
                            select(Photo.id)
                            .where(
                                Photo.status == PhotoStatus.AWAITING_UPLOAD,
                                Photo.created_at < cutoff,
                            )
                            .limit(batch)
                        )
                    )
                    .returning(Photo.storage_key)
                )
            )
            .scalars()
            .all()
        )
        await session.commit()
    if removed:
        # A half-finished upload may have left a file behind.
        await asyncio.to_thread(storage.delete_objects, list(removed))
        log.info("removed %d abandoned upload(s)", len(removed))
