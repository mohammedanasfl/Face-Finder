"""Photo endpoints for admins: the two-step upload and listing photos."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.dependencies import current_admin
from app.auth.models import User
from app.common.idempotency import run_idempotent
from app.database import get_session
from app.events.router import OwnedEvent
from app.photos import service
from app.photos.models import PhotoStatus
from app.photos.schemas import (
    CompleteRequest,
    CompleteResponse,
    PhotoOut,
    PhotoPage,
    UploadRequest,
    UploadResponse,
)

router = APIRouter(tags=["photos"])

Session = Annotated[AsyncSession, Depends(get_session)]
Admin = Annotated[User, Depends(current_admin)]


@router.post("/events/{event_id}/uploads", response_model=UploadResponse, status_code=201)
async def create_uploads(
    request: Request,
    body: UploadRequest,
    event: OwnedEvent,
    admin: Admin,
    session: Session,
    idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
) -> JSONResponse:
    """Step 1: get an upload URL for every new file.

    Send a fresh random `Idempotency-Key` (e.g. a UUID) and reuse it if you retry:
    the retry gets the same answer and nothing is created twice.
    """

    async def work() -> dict[str, object]:
        response = await service.create_uploads(session, event, body.files)
        return response.model_dump(mode="json")

    result = await run_idempotent(
        session,
        user_id=admin.id,
        key=idempotency_key,
        path=request.url.path,
        request_body=body.model_dump(mode="json"),
        status_code=201,
        work=work,
    )
    return JSONResponse(result.body, status_code=result.status_code, headers=result.headers)


@router.post("/events/{event_id}/uploads/complete", response_model=CompleteResponse)
async def complete_uploads(
    body: CompleteRequest, event: OwnedEvent, session: Session
) -> CompleteResponse:
    """Step 3: tell us which uploads finished. Safe to call again for the same photos."""
    return await service.complete_uploads(session, event, body.photo_ids)


@router.get("/events/{event_id}/photos", response_model=PhotoPage)
async def list_photos(
    event: OwnedEvent,
    session: Session,
    status: PhotoStatus | None = None,
    cursor: uuid.UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> PhotoPage:
    return await service.list_photos(session, event, status, cursor, limit)


@router.get("/photos/{photo_id}", response_model=PhotoOut)
async def get_photo(photo_id: uuid.UUID, admin: Admin, session: Session) -> PhotoOut:
    photo = await service.get_owned_photo(session, admin.id, photo_id)
    return service.to_photo_out(photo)
