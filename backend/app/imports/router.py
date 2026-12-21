"""Google Drive import endpoints."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.dependencies import current_admin
from app.auth.models import User
from app.common.idempotency import run_idempotent
from app.database import get_session
from app.events.router import OwnedEvent
from app.imports import service
from app.imports.models import ImportJob
from app.imports.schemas import DriveImportCreate, ImportJobOut

router = APIRouter(tags=["imports"])

Session = Annotated[AsyncSession, Depends(get_session)]
Admin = Annotated[User, Depends(current_admin)]


@router.post("/events/{event_id}/imports/drive", response_model=ImportJobOut, status_code=202)
async def start_drive_import(
    request: Request,
    body: DriveImportCreate,
    event: OwnedEvent,
    admin: Admin,
    session: Session,
    idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
) -> JSONResponse:
    """Queue an import of a public Drive folder. Poll GET /imports/{id} for progress.

    202 Accepted: the import runs in the background; this only records the job.
    """

    async def work() -> dict[str, object]:
        job = await service.create_import(session, event, admin, body.folder)
        return ImportJobOut.model_validate(job).model_dump(mode="json")

    result = await run_idempotent(
        session,
        user_id=admin.id,
        key=idempotency_key,
        path=request.url.path,
        request_body=body.model_dump(mode="json"),
        status_code=202,
        work=work,
    )
    return JSONResponse(result.body, status_code=result.status_code, headers=result.headers)


@router.get("/imports/{job_id}", response_model=ImportJobOut)
async def get_import(job_id: uuid.UUID, admin: Admin, session: Session) -> ImportJob:
    return await service.get_owned_import(session, admin, job_id)
