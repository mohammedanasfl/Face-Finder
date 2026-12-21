"""Tests for the Google Drive import, against a fake Drive (httpx.MockTransport).

No request leaves the machine: the fake answers like the real Drive API v3 would.
"""

import asyncio
import uuid
from collections.abc import Callable

import httpx
import pytest
from qdrant_client import AsyncQdrantClient
from redis.asyncio import Redis
from sqlalchemy import select

from app.config import get_settings
from app.database import SessionFactory
from app.faces.fake_engine import make_test_image
from app.faces.runner import FaceRunner
from app.imports.drive import FOLDER_TYPE, ApiKeyRejectedError, DriveClient, FolderNotFoundError
from app.imports.models import ImportJob, ImportStatus
from app.photos import storage
from app.photos.models import Photo, PhotoStatus
from app.worker.context import WorkerContext
from app.worker.import_jobs import claim_import, run_import
from tests.conftest import make_event, make_user

ROOT = "rootFolder0001"
SUB = "subFolder00001"
PHOTO_A = make_test_image([1])
PHOTO_B = make_test_image([2])


def fake_drive(
    *, page_size: int = 2, missing_folder: bool = False, seen_keys: list[str] | None = None
) -> Callable[[httpx.Request], httpx.Response]:
    """A tiny pretend Google Drive with one folder, a subfolder and a few files."""
    children = {
        ROOT: [
            {"id": "a", "name": "a.png", "mimeType": "image/png", "size": str(len(PHOTO_A))},
            {"id": "notes", "name": "notes.txt", "mimeType": "text/plain"},
            {"id": SUB, "name": "day 2", "mimeType": FOLDER_TYPE},
            {"id": "a-copy", "name": "a copy.png", "mimeType": "image/png"},
        ],
        SUB: [{"id": "b", "name": "b.png", "mimeType": "image/png"}],
    }
    contents = {"a": PHOTO_A, "a-copy": PHOTO_A, "b": PHOTO_B}

    def handle(request: httpx.Request) -> httpx.Response:
        if seen_keys is not None:
            seen_keys.append(request.headers.get("X-Goog-Api-Key", ""))
        path = request.url.path.removeprefix("/drive/v3/files")
        if path == "":  # files.list, one page at a time
            folder = request.url.params["q"].split("'")[1]
            start = int(request.url.params.get("pageToken", "0"))
            page = children[folder][start : start + page_size]
            body: dict[str, object] = {"files": page}
            if start + page_size < len(children[folder]):
                body["nextPageToken"] = str(start + page_size)
            return httpx.Response(200, json=body)
        file_id = path.lstrip("/")
        if request.url.params.get("alt") == "media":
            return httpx.Response(200, content=contents[file_id])
        if file_id == ROOT and not missing_folder:
            return httpx.Response(200, json={"id": ROOT, "mimeType": FOLDER_TYPE})
        return httpx.Response(404, json={"error": {"message": "File not found"}})

    return handle


async def test_listing_follows_pages_and_subfolders() -> None:
    keys: list[str] = []
    async with httpx.AsyncClient(transport=httpx.MockTransport(fake_drive(seen_keys=keys))) as http:
        drive = DriveClient("secret-key", http)
        files = [f async for f in drive.list_photos(ROOT, max_files=100)]

    assert sorted(f.id for f in files) == ["a", "a-copy", "b"]  # notes.txt skipped
    assert set(keys) == {"secret-key"}  # the key travels in a header, not the URL


async def test_listing_stops_at_the_file_limit() -> None:
    async with httpx.AsyncClient(transport=httpx.MockTransport(fake_drive())) as http:
        files = [f async for f in DriveClient("k", http).list_photos(ROOT, max_files=1)]
    assert len(files) == 1


async def test_a_private_or_missing_folder_is_reported_clearly() -> None:
    transport = httpx.MockTransport(fake_drive(missing_folder=True))
    async with httpx.AsyncClient(transport=transport) as http:
        with pytest.raises(FolderNotFoundError, match="Anyone with the link"):
            [f async for f in DriveClient("k", http).list_photos(ROOT, max_files=10)]


# The exact body Google sends when the key's project may not use the API.
KEY_DENIED = {
    "error": {
        "code": 403,
        "message": "Permission denied on the service.",
        "status": "PERMISSION_DENIED",
        "details": [
            {
                "@type": "type.googleapis.com/google.rpc.ErrorInfo",
                "reason": "ACCESS_DENIED",
                "domain": "googleapis.com",
                "metadata": {"service": "drive.googleapis.com"},
            }
        ],
    }
}


async def test_a_rejected_api_key_is_not_reported_as_a_missing_folder() -> None:
    transport = httpx.MockTransport(lambda request: httpx.Response(403, json=KEY_DENIED))
    async with httpx.AsyncClient(transport=transport) as http:
        with pytest.raises(ApiKeyRejectedError, match="ACCESS_DENIED"):
            [f async for f in DriveClient("k", http).list_photos(ROOT, max_files=10)]


@pytest.fixture
async def ctx(qdrant: AsyncQdrantClient, redis: Redis, face_runner: FaceRunner) -> WorkerContext:
    return WorkerContext(settings=get_settings(), faces=face_runner, qdrant=qdrant, redis=redis)


async def queue_import() -> tuple[uuid.UUID, uuid.UUID]:
    async with SessionFactory() as session:
        admin = await make_user(session)
        event = await make_event(session, admin)
        job = ImportJob(event_id=event.id, created_by=admin.id, drive_folder_id=ROOT)
        session.add(job)
        await session.commit()
        return event.id, job.id


@pytest.mark.usefixtures("committed_db", "bucket")
async def test_import_copies_photos_and_queues_them_once(ctx: WorkerContext) -> None:
    event_id, job_id = await queue_import()
    job = await claim_import(ctx)
    assert job is not None and job.id == job_id

    async with httpx.AsyncClient(transport=httpx.MockTransport(fake_drive())) as http:
        await run_import(ctx, job, http)

    async with SessionFactory() as session:
        saved = await session.get(ImportJob, job_id)
        photos = list(await session.scalars(select(Photo).where(Photo.event_id == event_id)))
    assert saved is not None
    assert (saved.status, saved.total_files, saved.imported_files) == (ImportStatus.COMPLETED, 3, 3)
    # a.png and "a copy.png" have the same content: the event keeps one copy.
    assert len(photos) == 2
    assert {p.status for p in photos} == {PhotoStatus.QUEUED}
    assert all(p.import_job_id == job_id for p in photos)
    stored = await asyncio.to_thread(storage.download_bytes, photos[0].storage_key)
    assert stored in (PHOTO_A, PHOTO_B)


@pytest.mark.usefixtures("committed_db", "bucket")
async def test_import_of_a_missing_folder_fails_without_retrying(ctx: WorkerContext) -> None:
    _, job_id = await queue_import()
    job = await claim_import(ctx)
    assert job is not None

    transport = httpx.MockTransport(fake_drive(missing_folder=True))
    async with httpx.AsyncClient(transport=transport) as http:
        await run_import(ctx, job, http)

    async with SessionFactory() as session:
        saved = await session.get(ImportJob, job_id)
    assert saved is not None and saved.status == ImportStatus.FAILED
    assert saved.last_error is not None and "not found" in saved.last_error


@pytest.mark.usefixtures("committed_db", "bucket")
async def test_drive_outages_are_retried_later(ctx: WorkerContext) -> None:
    _, job_id = await queue_import()
    job = await claim_import(ctx)
    assert job is not None

    transport = httpx.MockTransport(lambda request: httpx.Response(503))
    async with httpx.AsyncClient(transport=transport) as http:
        await run_import(ctx, job, http)

    async with SessionFactory() as session:
        saved = await session.get(ImportJob, job_id)
    assert saved is not None and saved.status == ImportStatus.QUEUED
    assert saved.retry_after is not None
