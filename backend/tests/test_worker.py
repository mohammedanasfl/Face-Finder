"""Tests for the background worker: claiming, processing, retries and cleanup.

The worker opens its own database sessions and commits for real, so these tests
use `committed_db` (tables emptied before and after) instead of a rolled-back session.
"""

import asyncio
import hashlib
import json
import uuid
from datetime import date, timedelta
from typing import Any

import pytest
from qdrant_client import AsyncQdrantClient
from redis.asyncio import Redis
from redis.asyncio.client import PubSub
from sqlalchemy import func, select, update

from app.config import get_settings
from app.database import SessionFactory
from app.events.models import Event, EventStatus
from app.events.progress import progress_channel
from app.faces.fake_engine import make_test_image, person_vector
from app.faces.runner import FaceRunner
from app.faces.vector_store import search_photos
from app.photos import storage
from app.photos.models import Face, Photo, PhotoStatus
from app.worker.context import WorkerContext
from app.worker.maintenance import (
    delete_abandoned_uploads,
    delete_due_events,
    requeue_expired_leases,
)
from app.worker.photo_jobs import ClaimedPhoto, claim_photos, process_photo, save_results
from tests.conftest import make_event, make_user

pytestmark = pytest.mark.usefixtures("committed_db", "bucket")


@pytest.fixture
async def ctx(qdrant: AsyncQdrantClient, redis: Redis, face_runner: FaceRunner) -> WorkerContext:
    return WorkerContext(settings=get_settings(), faces=face_runner, qdrant=qdrant, redis=redis)


async def new_event() -> Event:
    async with SessionFactory() as session:
        event = await make_event(session, await make_user(session))
        await session.commit()
    return event


async def queue_photo(event: Event, content: bytes, *, upload: bool = True) -> uuid.UUID:
    """A photo that is in storage and waiting for the worker, as after an upload."""
    key = f"events/{event.id}/{uuid.uuid4()}.png"
    if upload:
        await asyncio.to_thread(storage.upload_bytes, key, content, "image/png")
    async with SessionFactory() as session:
        photo = Photo(
            event_id=event.id,
            storage_key=key,
            original_filename="photo.png",
            content_type="image/png",
            size_bytes=len(content),
            sha256=hashlib.sha256(content + key.encode()).digest(),
            status=PhotoStatus.QUEUED,
        )
        session.add(photo)
        await session.commit()
        return photo.id


async def next_message(listener: PubSub) -> dict[str, Any]:
    """The next published message. (The first read returns the "subscribed" notice.)"""
    for _ in range(5):
        message = await listener.get_message(ignore_subscribe_messages=True, timeout=1)
        if message is not None:
            return message
    raise AssertionError("no message was published")


async def load_photo(photo_id: uuid.UUID) -> Photo:
    async with SessionFactory() as session:
        photo = await session.get(Photo, photo_id)
        assert photo is not None
        return photo


async def test_two_workers_never_claim_the_same_photo(ctx: WorkerContext) -> None:
    event = await new_event()
    queued = {await queue_photo(event, b"x", upload=False) for _ in range(6)}

    # Two workers asking at the same moment, on separate connections.
    first, second = await asyncio.gather(claim_photos(ctx, 4), claim_photos(ctx, 4))
    first_ids = {job.id for job in first}
    second_ids = {job.id for job in second}

    assert first_ids.isdisjoint(second_ids)
    assert first_ids | second_ids == queued
    photo = await load_photo(first[0].id)
    assert photo.status == PhotoStatus.PROCESSING
    assert photo.attempts == 1
    assert photo.lease_until is not None


async def test_processing_indexes_faces_and_makes_them_searchable(
    ctx: WorkerContext, redis: Redis
) -> None:
    event = await new_event()
    photo_id = await queue_photo(event, make_test_image([2, None, 9]))
    listener = redis.pubsub()
    await listener.subscribe(progress_channel(event.id))

    [job] = await claim_photos(ctx, 1)
    await process_photo(ctx, job)

    photo = await load_photo(photo_id)
    assert (photo.status, photo.face_count, photo.width, photo.height) == (
        PhotoStatus.INDEXED,
        2,
        300,
        100,
    )
    async with SessionFactory() as session:
        faces = list(await session.scalars(select(Face).where(Face.photo_id == photo_id)))
        refreshed = await session.get(Event, event.id)
    assert len(faces) == 2
    assert len(faces[0].embedding) == 512 * 2  # float16 backup copy
    assert refreshed is not None and refreshed.index_version == 1  # cached searches go stale
    thumbnail = await asyncio.to_thread(
        storage.download_bytes, storage.thumbnail_key(photo.storage_key)
    )
    assert thumbnail[:2] == b"\xff\xd8"  # a JPEG preview was saved

    hits = await search_photos(
        ctx.qdrant,
        ctx.settings.qdrant_collection,
        event.id,
        person_vector(9),
        min_similarity=0.35,
        max_photos=10,
    )
    assert [photo for photo, _ in hits] == [photo_id]

    message = await next_message(listener)
    assert json.loads(message["data"])["indexed"] == 1
    await listener.aclose()


async def test_a_photo_without_faces_is_indexed_with_zero(ctx: WorkerContext) -> None:
    event = await new_event()
    photo_id = await queue_photo(event, make_test_image([None]))
    [job] = await claim_photos(ctx, 1)
    await process_photo(ctx, job)

    photo = await load_photo(photo_id)
    assert (photo.status, photo.face_count) == (PhotoStatus.INDEXED, 0)


async def test_a_broken_image_fails_at_once(ctx: WorkerContext) -> None:
    event = await new_event()
    photo_id = await queue_photo(event, b"not an image at all")
    [job] = await claim_photos(ctx, 1)
    await process_photo(ctx, job)

    photo = await load_photo(photo_id)
    assert photo.status == PhotoStatus.FAILED  # retrying wouldn't help
    assert photo.last_error is not None and "Could not read the image" in photo.last_error


async def test_temporary_errors_retry_later_then_give_up(ctx: WorkerContext) -> None:
    event = await new_event()
    photo_id = await queue_photo(event, b"x", upload=False)  # download will fail

    [job] = await claim_photos(ctx, 1)
    await process_photo(ctx, job)
    photo = await load_photo(photo_id)
    assert photo.status == PhotoStatus.QUEUED
    assert photo.retry_after is not None  # backoff: not picked up straight away
    assert await claim_photos(ctx, 1) == []

    # Pretend the backoff passed, and fail until attempts run out.
    for _ in range(ctx.settings.max_attempts - 1):
        async with SessionFactory() as session:
            await session.execute(update(Photo).values(retry_after=None))
            await session.commit()
        [job] = await claim_photos(ctx, 1)
        await process_photo(ctx, job)

    photo = await load_photo(photo_id)
    assert photo.status == PhotoStatus.FAILED
    assert photo.attempts == ctx.settings.max_attempts


async def test_a_worker_that_lost_its_lease_cannot_save(ctx: WorkerContext) -> None:
    event = await new_event()
    photo_id = await queue_photo(event, b"x", upload=False)
    [job] = await claim_photos(ctx, 1)

    # Meanwhile the lease expired and another worker claimed the photo again.
    async with SessionFactory() as session:
        await session.execute(update(Photo).values(attempts=Photo.attempts + 1))
        await session.commit()

    stale = ClaimedPhoto(job.id, job.event_id, job.storage_key, job.attempts)
    image_stub = type("Image", (), {"width": 1, "height": 1})()
    async with SessionFactory() as session:
        saved = await save_results(session, stale, image_stub, [], [])  # type: ignore[arg-type]
        await session.commit()
    assert saved is False
    assert (await load_photo(photo_id)).status == PhotoStatus.PROCESSING


async def test_photos_of_archived_events_are_not_processed(ctx: WorkerContext) -> None:
    event = await new_event()
    await queue_photo(event, b"x", upload=False)
    async with SessionFactory() as session:
        await session.execute(update(Event).values(status=EventStatus.ARCHIVED))
        await session.commit()
    assert await claim_photos(ctx, 5) == []


async def test_expired_leases_are_requeued_or_failed(ctx: WorkerContext) -> None:
    event = await new_event()
    crashed = await queue_photo(event, b"a", upload=False)
    worn_out = await queue_photo(event, b"b", upload=False)
    async with SessionFactory() as session:
        await session.execute(
            update(Photo).values(
                status=PhotoStatus.PROCESSING, lease_until=func.now() - timedelta(minutes=1)
            )
        )
        await session.execute(
            update(Photo).where(Photo.id == worn_out).values(attempts=ctx.settings.max_attempts)
        )
        await session.commit()

    await requeue_expired_leases(ctx)

    assert (await load_photo(crashed)).status == PhotoStatus.QUEUED
    assert (await load_photo(worn_out)).status == PhotoStatus.FAILED


async def test_deleting_an_event_removes_files_vectors_and_rows(ctx: WorkerContext) -> None:
    event = await new_event()
    photo_id = await queue_photo(event, make_test_image([4]))
    [job] = await claim_photos(ctx, 1)
    await process_photo(ctx, job)
    photo = await load_photo(photo_id)

    async with SessionFactory() as session:
        await session.execute(update(Event).values(delete_after=date.today() - timedelta(days=1)))
        await session.commit()
    await delete_due_events(ctx)

    async with SessionFactory() as session:
        assert await session.get(Event, event.id) is None
        assert await session.scalar(select(func.count()).select_from(Face)) == 0
    assert await asyncio.to_thread(storage.object_size, photo.storage_key) is None
    hits = await search_photos(
        ctx.qdrant,
        ctx.settings.qdrant_collection,
        event.id,
        person_vector(4),
        min_similarity=0.35,
        max_photos=10,
    )
    assert hits == []


async def test_abandoned_uploads_are_cleaned_up(ctx: WorkerContext) -> None:
    event = await new_event()
    photo_id = await queue_photo(event, b"x", upload=False)
    async with SessionFactory() as session:
        await session.execute(
            update(Photo).values(
                status=PhotoStatus.AWAITING_UPLOAD, created_at=func.now() - timedelta(days=2)
            )
        )
        await session.commit()

    await delete_abandoned_uploads(ctx)

    async with SessionFactory() as session:
        assert await session.get(Photo, photo_id) is None
