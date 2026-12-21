"""Processing photos: find the faces, save them, make them searchable.

The life of one photo job:

  claim_photos()   One short transaction: pick queued photos nobody else holds
                   (FOR UPDATE SKIP LOCKED), mark them `processing` with a lease,
                   commit. No transaction stays open while we work: open
                   transactions hold locks and block Postgres' cleanup (VACUUM).

  process_photo()  Download, detect faces (in a thread), write vectors to Qdrant,
                   then save everything in Postgres in one transaction.

Why Qdrant first, Postgres second? If we crash between the two, Postgres still
says `processing`; the lease runs out and the photo is retried, overwriting the
same Qdrant points (their ids are deterministic). The other order could leave
Postgres saying `indexed` for faces Qdrant never got: unsearchable, forever.

`attempts` doubles as a "fencing token": every claim increases it, and a worker
may only save results if attempts is still the value it claimed with. If our lease
expired and another worker re-claimed the photo, our late save changes nothing.
"""

import asyncio
import logging
import uuid
from dataclasses import dataclass

import numpy as np
from sqlalchemy import delete, func, insert, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import SessionFactory
from app.events.models import Event, EventStatus
from app.events.progress import publish_progress
from app.faces.engine import DetectedFace
from app.faces.images import DecodedImage, InvalidImageError, make_thumbnail
from app.faces.vector_store import face_id, replace_photo_faces
from app.photos import storage
from app.photos.models import Face, Photo, PhotoStatus
from app.worker.context import WorkerContext

log = logging.getLogger(__name__)


@dataclass
class ClaimedPhoto:
    id: uuid.UUID
    event_id: uuid.UUID
    storage_key: str
    attempts: int  # the fencing token: see the module docstring


async def claim_photos(ctx: WorkerContext, limit: int) -> list[ClaimedPhoto]:
    """Take up to `limit` queued photos for this worker.

    WITH next_photos AS (
        SELECT photos.id FROM photos JOIN events ON events.id = photos.event_id
        WHERE photos.status = 'queued' AND events.status != 'archived'
          AND (photos.retry_after IS NULL OR photos.retry_after <= now())
        ORDER BY photos.created_at
        LIMIT :limit
        FOR UPDATE OF photos SKIP LOCKED      -- skip rows another worker holds
    )
    UPDATE photos SET status = 'processing', attempts = attempts + 1, ...
    FROM next_photos WHERE photos.id = next_photos.id
    RETURNING ...
    """
    next_photos = (
        select(Photo.id)
        .join(Event, Event.id == Photo.event_id)
        .where(
            Photo.status == PhotoStatus.QUEUED,
            Event.status != EventStatus.ARCHIVED,  # about to be deleted: don't bother
            or_(Photo.retry_after.is_(None), Photo.retry_after <= func.now()),
        )
        .order_by(Photo.created_at)
        .limit(limit)
        .with_for_update(skip_locked=True, of=Photo)  # lock photos, not events
        .cte("next_photos")
    )
    claim = (
        update(Photo)
        .where(Photo.id == next_photos.c.id)
        .values(
            status=PhotoStatus.PROCESSING,
            attempts=Photo.attempts + 1,
            lease_until=func.now() + ctx.lease,
        )
        .returning(Photo.id, Photo.event_id, Photo.storage_key, Photo.attempts)
    )
    async with SessionFactory() as session:
        rows = (await session.execute(claim)).all()
        await session.commit()
    return [ClaimedPhoto(*row) for row in rows]


async def process_photo(ctx: WorkerContext, job: ClaimedPhoto) -> None:
    """Run one claimed photo through the whole pipeline. Never raises."""
    try:
        data = await asyncio.to_thread(storage.download_bytes, job.storage_key)
        image, faces = await ctx.faces.analyze(data)
        # We have the photo decoded and shrunk already: save a small preview for grids.
        thumbnail = await asyncio.to_thread(make_thumbnail, image)
        await asyncio.to_thread(
            storage.upload_bytes, storage.thumbnail_key(job.storage_key), thumbnail, "image/jpeg"
        )
        ids = [face_id(job.id, index) for index in range(len(faces))]
        await replace_photo_faces(
            ctx.qdrant,
            ctx.settings.qdrant_collection,
            job.event_id,
            job.id,
            [(fid, face.embedding) for fid, face in zip(ids, faces, strict=True)],
        )
        async with SessionFactory() as session:
            saved = await save_results(session, job, image, faces, ids)
            await session.commit()
            if saved:
                await publish_progress(ctx.redis, session, job.event_id)
        log.info("photo %s: %d face(s)%s", job.id, len(faces), "" if saved else " (lease lost)")
    except InvalidImageError as exc:
        await record_failure(ctx, job, str(exc), retry=False)  # retrying won't help
    except Exception as exc:
        log.exception("photo %s failed (attempt %d)", job.id, job.attempts)
        await record_failure(ctx, job, f"{type(exc).__name__}: {exc}", retry=True)


async def save_results(
    session: AsyncSession,
    job: ClaimedPhoto,
    image: DecodedImage,
    faces: list[DetectedFace],
    ids: list[uuid.UUID],
) -> bool:
    """Save the faces and mark the photo indexed, in one transaction.

    Returns False (and changes nothing) if this worker no longer holds the photo.
    """
    marked = await session.execute(
        update(Photo)
        .where(
            Photo.id == job.id,
            Photo.status == PhotoStatus.PROCESSING,
            Photo.attempts == job.attempts,  # the fencing check
        )
        .values(
            status=PhotoStatus.INDEXED,
            face_count=len(faces),
            width=image.width,
            height=image.height,
            lease_until=None,
            retry_after=None,
            last_error=None,
        )
    )
    if marked.rowcount == 0:  # type: ignore[attr-defined]
        return False

    await session.execute(delete(Face).where(Face.photo_id == job.id))  # from older attempts
    if faces:
        await session.execute(
            insert(Face),
            [
                {
                    "id": fid,
                    "photo_id": job.id,
                    "event_id": job.event_id,
                    "x1": face.x1,
                    "y1": face.y1,
                    "x2": face.x2,
                    "y2": face.y2,
                    "det_score": min(1.0, max(0.0, face.score)),
                    # Backup copy at half precision: 1 KB instead of 2 KB per face.
                    "embedding": face.embedding.astype(np.float16).tobytes(),
                }
                for fid, face in zip(ids, faces, strict=True)
            ],
        )
        # New faces change search results, so cached results must go stale.
        await session.execute(
            update(Event)
            .where(Event.id == job.event_id)
            .values(index_version=Event.index_version + 1)
        )
    return True


async def record_failure(ctx: WorkerContext, job: ClaimedPhoto, error: str, *, retry: bool) -> None:
    give_up = not retry or job.attempts >= ctx.settings.max_attempts
    try:
        async with SessionFactory() as session:
            await session.execute(
                update(Photo)
                .where(
                    Photo.id == job.id,
                    Photo.status == PhotoStatus.PROCESSING,
                    Photo.attempts == job.attempts,
                )
                .values(
                    status=PhotoStatus.FAILED if give_up else PhotoStatus.QUEUED,
                    lease_until=None,
                    retry_after=None if give_up else func.now() + ctx.backoff(job.attempts),
                    last_error=error[:1000],
                )
            )
            await session.commit()
            if give_up:
                await publish_progress(ctx.redis, session, job.event_id)
    except Exception:
        # Even this failed (database down?). The lease will run out and the
        # maintenance job will put the photo back in the queue.
        log.exception("could not record the failure of photo %s", job.id)
