"""Photo logic: the two-step upload, listing photos, deleting one.

Upload flow (the photo file never passes through our API):
  1. create_uploads():   the browser lists its files (name, type, size, SHA-256).
                         We create one `awaiting_upload` row per new file and return
                         a presigned PUT URL for each. Files the event already has
                         are reported as duplicates and skipped.
  2. The browser PUTs each file straight to storage.
  3. complete_uploads(): the browser says which uploads finished. We check each
                         file really is in storage, mark the photo `queued`, and
                         wake the workers with NOTIFY.
"""

import asyncio
import uuid

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.errors import AppError, not_found
from app.events.models import Event, EventStatus
from app.photos import storage
from app.photos.models import Photo, PhotoStatus
from app.photos.schemas import (
    FILE_EXTENSIONS,
    CompleteResponse,
    FileToUpload,
    PhotoOut,
    PhotoPage,
    UploadResponse,
    UploadTarget,
)

# Workers run LISTEN photos_queued and wake up as soon as this is sent.
PHOTOS_QUEUED_CHANNEL = "photos_queued"


def storage_key(event_id: uuid.UUID, sha256_hex: str, content_type: str) -> str:
    # Named after the file's hash: the same file always gets the same key.
    return f"events/{event_id}/{sha256_hex}{FILE_EXTENSIONS[content_type]}"


async def create_uploads(
    session: AsyncSession, event: Event, files: list[FileToUpload]
) -> UploadResponse:
    if event.status == EventStatus.ARCHIVED:
        raise AppError(409, "This event is archived; no new photos can be added")

    rows = [
        {
            "event_id": event.id,
            "storage_key": storage_key(event.id, file.sha256, file.content_type),
            "original_filename": file.filename,
            "content_type": file.content_type,
            "size_bytes": file.size_bytes,
            "sha256": bytes.fromhex(file.sha256),
        }
        for file in files
    ]
    # One INSERT for the whole batch. ON CONFLICT DO NOTHING skips files the event
    # already has (the UNIQUE (event_id, sha256) constraint), including the same
    # file listed twice in this request. RETURNING tells us which rows were new.
    result = await session.execute(
        insert(Photo)
        .values(rows)
        .on_conflict_do_nothing(index_elements=["event_id", "sha256"])
        .returning(Photo.id, Photo.sha256)
    )
    new_photo_ids = {sha256: photo_id for photo_id, sha256 in result.all()}

    uploads: list[UploadTarget] = []
    duplicates: list[str] = []
    for file in files:
        photo_id = new_photo_ids.pop(bytes.fromhex(file.sha256), None)
        if photo_id is None:
            duplicates.append(file.filename)
            continue
        key = storage_key(event.id, file.sha256, file.content_type)
        uploads.append(
            UploadTarget(
                photo_id=photo_id,
                filename=file.filename,
                sha256=file.sha256,
                upload_url=storage.presigned_upload_url(key, file.content_type),
                headers={"Content-Type": file.content_type},
            )
        )
    return UploadResponse(uploads=uploads, duplicates=duplicates)


async def complete_uploads(
    session: AsyncSession, event: Event, photo_ids: list[uuid.UUID]
) -> CompleteResponse:
    # FOR UPDATE: if the browser calls "complete" twice at once, the second call
    # waits here and then sees the photos are already queued.
    photos = await session.scalars(
        select(Photo).where(Photo.event_id == event.id, Photo.id.in_(photo_ids)).with_for_update()
    )
    queued: list[uuid.UUID] = []
    missing: list[uuid.UUID] = []

    for photo in photos:
        if photo.status != PhotoStatus.AWAITING_UPLOAD:
            continue
        # Never trust the browser: check the file really arrived in storage.
        size = await asyncio.to_thread(storage.object_size, photo.storage_key)
        if size is None:
            missing.append(photo.id)
            continue
        photo.size_bytes = size
        photo.status = PhotoStatus.QUEUED
        queued.append(photo.id)

    if queued:
        # NOTIFY is delivered when this transaction commits, never before, so a
        # worker can't wake up and find the photos still unqueued.
        await session.execute(
            text("SELECT pg_notify(:channel, :event_id)"),
            {"channel": PHOTOS_QUEUED_CHANNEL, "event_id": str(event.id)},
        )

    # Everything else: ids from another event, unknown ids, or photos already queued.
    handled = set(queued) | set(missing)
    ignored = [photo_id for photo_id in dict.fromkeys(photo_ids) if photo_id not in handled]
    return CompleteResponse(queued=queued, missing=missing, ignored=ignored)


def to_photo_out(photo: Photo) -> PhotoOut:
    uploaded = photo.status != PhotoStatus.AWAITING_UPLOAD
    return PhotoOut(
        id=photo.id,
        original_filename=photo.original_filename,
        status=photo.status,
        size_bytes=photo.size_bytes,
        face_count=photo.face_count,
        last_error=photo.last_error,
        created_at=photo.created_at,
        view_url=storage.presigned_download_url(photo.storage_key) if uploaded else None,
        thumbnail_url=(
            storage.presigned_download_url(storage.thumbnail_key(photo.storage_key))
            if photo.status == PhotoStatus.INDEXED
            else None
        ),
    )


async def list_photos(
    session: AsyncSession,
    event: Event,
    status: PhotoStatus | None,
    cursor: uuid.UUID | None,
    limit: int,
) -> PhotoPage:
    query = (
        select(Photo).where(Photo.event_id == event.id).order_by(Photo.id.desc()).limit(limit + 1)
    )
    if status is not None:
        query = query.where(Photo.status == status)
    if cursor is not None:
        query = query.where(Photo.id < cursor)
    rows = list(await session.scalars(query))
    items = rows[:limit]
    return PhotoPage(
        items=[to_photo_out(photo) for photo in items],
        next_cursor=items[-1].id if len(rows) > limit else None,
    )


async def get_owned_photo(session: AsyncSession, owner_id: uuid.UUID, photo_id: uuid.UUID) -> Photo:
    photo = await session.scalar(
        select(Photo)
        .join(Event, Event.id == Photo.event_id)
        .where(Photo.id == photo_id, Event.owner_id == owner_id)
    )
    if photo is None:
        raise not_found("Photo")
    return photo
