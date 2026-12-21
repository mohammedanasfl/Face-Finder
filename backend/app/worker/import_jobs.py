"""Importing a Google Drive folder.

Claimed exactly like photos (SKIP LOCKED + lease + fencing on `attempts`). Then:
  1. list the folder (all pages, all subfolders);
  2. for each photo, a few at a time: download it, put it in our storage, and add
     a `queued` photo row. Each row is committed (and NOTIFY sent) right away, so
     the photo workers start on the first photos while the import continues.

Files the event already has are skipped by the same ON CONFLICT rule as uploads,
which also makes a retried import safe: nothing is added twice.
"""

import asyncio
import hashlib
import logging
import uuid
from dataclasses import dataclass

import httpx
from sqlalchemy import func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert

from app.database import SessionFactory
from app.imports.drive import (
    DriveClient,
    DriveError,
    DriveFile,
    FileSkippedError,
    PermanentDriveError,
)
from app.imports.models import ImportJob, ImportStatus
from app.photos import storage
from app.photos.models import Photo, PhotoStatus
from app.photos.service import PHOTOS_QUEUED_CHANNEL, storage_key
from app.worker.context import WorkerContext

log = logging.getLogger(__name__)
PARALLEL_DOWNLOADS = 4


class LeaseLostError(Exception):
    """Another worker took this import over (our lease ran out). Stop quietly."""


@dataclass
class ClaimedImport:
    id: uuid.UUID
    event_id: uuid.UUID
    folder_id: str
    attempts: int


async def claim_import(ctx: WorkerContext) -> ClaimedImport | None:
    next_job = (
        select(ImportJob.id)
        .where(
            ImportJob.status == ImportStatus.QUEUED,
            or_(ImportJob.retry_after.is_(None), ImportJob.retry_after <= func.now()),
        )
        .order_by(ImportJob.created_at)
        .limit(1)
        .with_for_update(skip_locked=True)
        .cte("next_job")
    )
    claim = (
        update(ImportJob)
        .where(ImportJob.id == next_job.c.id)
        .values(
            status=ImportStatus.RUNNING,
            attempts=ImportJob.attempts + 1,
            lease_until=func.now() + ctx.lease,
            imported_files=0,
        )
        .returning(ImportJob.id, ImportJob.event_id, ImportJob.drive_folder_id, ImportJob.attempts)
    )
    async with SessionFactory() as session:
        row = (await session.execute(claim)).first()
        await session.commit()
    return ClaimedImport(*row) if row else None


def _owned(job: ClaimedImport) -> tuple:  # type: ignore[type-arg]
    """WHERE conditions meaning "this worker still holds the import"."""
    return (
        ImportJob.id == job.id,
        ImportJob.status == ImportStatus.RUNNING,
        ImportJob.attempts == job.attempts,
    )


async def run_import(ctx: WorkerContext, job: ClaimedImport, http: httpx.AsyncClient) -> None:
    """Run one claimed import to the end. Never raises."""
    api_key = ctx.settings.google_api_key
    if api_key is None:
        await finish(ctx, job, ImportStatus.FAILED, "Drive import is not configured on the server")
        return
    drive = DriveClient(api_key.get_secret_value(), http)

    try:
        files = [f async for f in drive.list_photos(job.folder_id, ctx.settings.max_import_files)]
        await update_job(job, total_files=len(files))
        skipped: list[str] = []
        limit = asyncio.Semaphore(PARALLEL_DOWNLOADS)

        async def import_with_limit(file: DriveFile) -> None:
            async with limit:
                try:
                    await import_file(ctx, job, drive, file)
                except FileSkippedError as exc:
                    skipped.append(str(exc))
                    await update_job(job, imported_files=ImportJob.imported_files + 1)

        # A TaskGroup runs all tasks at once; if one fails with an unexpected
        # error, it cancels the others and raises: the whole import is retried.
        async with asyncio.TaskGroup() as group:
            for file in files:
                group.create_task(import_with_limit(file))

        note = f"{len(skipped)} file(s) skipped, e.g. {skipped[0]}" if skipped else None
        await finish(ctx, job, ImportStatus.COMPLETED, note)
        log.info("import %s: %d files, %d skipped", job.id, len(files), len(skipped))
    # `except*` (Python 3.11+) picks errors out of the ExceptionGroup a TaskGroup
    # raises. It also catches ordinary errors raised before the TaskGroup started.
    except* LeaseLostError:
        log.warning("import %s was taken over by another worker", job.id)
    except* PermanentDriveError as group:
        await finish(ctx, job, ImportStatus.FAILED, str(group.exceptions[0]))
    except* Exception as group:
        error = group.exceptions[0]
        log.error("import %s failed: %r", job.id, error)
        retry = isinstance(error, (DriveError, httpx.HTTPError, OSError))
        await finish(ctx, job, ImportStatus.FAILED, f"{type(error).__name__}: {error}", retry=retry)


async def import_file(
    ctx: WorkerContext, job: ClaimedImport, drive: DriveClient, file: DriveFile
) -> None:
    data = await drive.download(file, ctx.settings.max_upload_bytes)
    sha256 = hashlib.sha256(data).digest()
    key = storage_key(job.event_id, sha256.hex(), file.content_type)
    await asyncio.to_thread(storage.upload_bytes, key, data, file.content_type)

    async with SessionFactory() as session:
        await session.execute(
            insert(Photo)
            .values(
                event_id=job.event_id,
                import_job_id=job.id,
                storage_key=key,
                original_filename=file.name,
                content_type=file.content_type,
                size_bytes=len(data),
                sha256=sha256,
                status=PhotoStatus.QUEUED,
            )
            .on_conflict_do_nothing()  # the event already has this file
        )
        progress = await session.execute(
            update(ImportJob)
            .where(*_owned(job))
            .values(
                imported_files=ImportJob.imported_files + 1,
                lease_until=func.now() + ctx.lease,  # still alive: extend the lease
            )
        )
        if progress.rowcount == 0:  # type: ignore[attr-defined]
            raise LeaseLostError  # rolls back this photo too
        await session.execute(
            text("SELECT pg_notify(:channel, :event_id)"),
            {"channel": PHOTOS_QUEUED_CHANNEL, "event_id": str(job.event_id)},
        )
        await session.commit()


async def update_job(job: ClaimedImport, **values: object) -> None:
    async with SessionFactory() as session:
        result = await session.execute(update(ImportJob).where(*_owned(job)).values(**values))
        await session.commit()
    if result.rowcount == 0:  # type: ignore[attr-defined]
        raise LeaseLostError


async def finish(
    ctx: WorkerContext,
    job: ClaimedImport,
    status: ImportStatus,
    note: str | None,
    *,
    retry: bool = False,
) -> None:
    if retry and job.attempts < ctx.settings.max_attempts:
        values: dict[str, object] = {
            "status": ImportStatus.QUEUED,
            "retry_after": func.now() + ctx.backoff(job.attempts),
        }
    else:
        values = {"status": status, "retry_after": None}
    try:
        async with SessionFactory() as session:
            await session.execute(
                update(ImportJob)
                .where(*_owned(job))
                .values(**values, lease_until=None, last_error=note[:1000] if note else None)
            )
            await session.commit()
    except Exception:
        log.exception("could not save the result of import %s", job.id)
