"""The attendee's selfie search endpoint."""

from typing import Annotated

from fastapi import APIRouter, Depends, Request, UploadFile
from qdrant_client import AsyncQdrantClient
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.dependencies import Guest, current_guest
from app.common.errors import AppError
from app.common.rate_limit import RateLimit
from app.common.redis import get_redis
from app.config import get_settings
from app.database import get_session
from app.faces.runner import FaceRunner
from app.search import service
from app.search.schemas import SearchResponse

router = APIRouter(prefix="/public", tags=["attendees"])
search_limit = RateLimit("search", per_minute=get_settings().search_rate_limit)


def get_qdrant(request: Request) -> AsyncQdrantClient:
    qdrant: AsyncQdrantClient = request.app.state.qdrant
    return qdrant


def get_face_runner(request: Request) -> FaceRunner:
    runner: FaceRunner = request.app.state.faces
    return runner


@router.post("/search", response_model=SearchResponse, dependencies=[Depends(search_limit)])
async def search(
    selfie: UploadFile,
    guest: Annotated[Guest, Depends(current_guest)],
    session: Annotated[AsyncSession, Depends(get_session)],
    redis: Annotated[Redis, Depends(get_redis)],
    qdrant: Annotated[AsyncQdrantClient, Depends(get_qdrant)],
    faces: Annotated[FaceRunner, Depends(get_face_runner)],
) -> SearchResponse:
    """Upload a selfie (multipart form field `selfie`); get the photos you're in.

    Needs the guest token from `POST /public/events/{share_code}/session`.
    """
    settings = get_settings()
    # Limit per attendee as well as per IP (many guests can share one Wi-Fi IP).
    if settings.rate_limit_enabled:
        await search_limit.hit(redis, f"guest:{guest.session_id}")

    if not (selfie.content_type or "").startswith("image/"):
        raise AppError(415, "Please upload a photo (JPEG, PNG, WebP or HEIC)")
    data = await selfie.read(settings.max_selfie_bytes + 1)
    if len(data) > settings.max_selfie_bytes:
        raise AppError(413, f"The photo is larger than {settings.max_selfie_bytes // 2**20} MB")
    if not data:
        raise AppError(422, "The uploaded photo is empty")

    return await service.search_by_selfie(session, redis, qdrant, faces, guest.event_id, data)
