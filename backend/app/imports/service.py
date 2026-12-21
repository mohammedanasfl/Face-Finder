"""Drive import logic. The API only records the job; a worker does the importing."""

import uuid

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.models import User
from app.common.errors import AppError, not_found
from app.config import get_settings
from app.events.models import Event, EventStatus
from app.imports.models import ImportJob

IMPORTS_QUEUED_CHANNEL = "imports_queued"


async def create_import(
    session: AsyncSession, event: Event, admin: User, folder_id: str
) -> ImportJob:
    if get_settings().google_api_key is None:
        raise AppError(503, "Google Drive import is not set up on this server (GOOGLE_API_KEY)")
    if event.status == EventStatus.ARCHIVED:
        raise AppError(409, "This event is archived; no new photos can be added")
    job = ImportJob(event_id=event.id, created_by=admin.id, drive_folder_id=folder_id)
    session.add(job)
    await session.flush()
    await session.refresh(job)  # load the defaults Postgres filled in
    await session.execute(
        text("SELECT pg_notify(:channel, :job_id)"),
        {"channel": IMPORTS_QUEUED_CHANNEL, "job_id": str(job.id)},
    )
    return job


async def get_owned_import(session: AsyncSession, admin: User, job_id: uuid.UUID) -> ImportJob:
    job = await session.scalar(
        select(ImportJob)
        .join(Event, Event.id == ImportJob.event_id)
        .where(ImportJob.id == job_id, Event.owner_id == admin.id)
    )
    if job is None:
        raise not_found("Import")
    return job
