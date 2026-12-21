"""Event endpoints: admin management, plus the public endpoints behind share links."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.dependencies import current_admin
from app.auth.models import User
from app.common.rate_limit import RateLimit
from app.common.redis import get_redis
from app.config import get_settings
from app.database import get_session
from app.events import service
from app.events.models import Event
from app.events.progress import progress_channel, stream_progress
from app.events.schemas import (
    EventCreate,
    EventOut,
    EventPage,
    EventProgress,
    EventStats,
    EventUpdate,
    GuestSessionCreate,
    GuestSessionOut,
    PublicEventOut,
)

router = APIRouter(tags=["events"])
public_router = APIRouter(prefix="/public", tags=["attendees"])

Session = Annotated[AsyncSession, Depends(get_session)]
Admin = Annotated[User, Depends(current_admin)]
guest_session_limit = RateLimit("guest-session", per_minute=get_settings().guest_session_rate_limit)


async def owned_event(event_id: uuid.UUID, admin: Admin, session: Session) -> Event:
    """Dependency: the event from the URL, checked to belong to the caller."""
    return await service.get_owned_event(session, admin, event_id)


OwnedEvent = Annotated[Event, Depends(owned_event)]


@router.post("/events", response_model=EventOut, status_code=201)
async def create_event(body: EventCreate, admin: Admin, session: Session) -> Event:
    return await service.create_event(session, admin, body)


@router.get("/events", response_model=EventPage)
async def list_events(
    admin: Admin,
    session: Session,
    cursor: uuid.UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> EventPage:
    return await service.list_events(session, admin, cursor, limit)


@router.get("/events/{event_id}", response_model=EventOut)
async def get_event(event: OwnedEvent) -> Event:
    return event


@router.patch("/events/{event_id}", response_model=EventOut)
async def update_event(body: EventUpdate, event: OwnedEvent, session: Session) -> Event:
    return await service.update_event(session, event, body)


@router.delete("/events/{event_id}", response_model=EventOut, status_code=202)
async def delete_event(event: OwnedEvent, session: Session) -> Event:
    """Archive now; photos, faces and vectors are deleted by the worker shortly after."""
    return await service.schedule_deletion(session, event)


@router.post("/events/{event_id}/share-code", response_model=EventOut)
async def rotate_share_code(event: OwnedEvent, session: Session) -> Event:
    return await service.rotate_share_code(session, event)


@router.get("/events/{event_id}/progress", response_model=EventProgress)
async def event_progress(event: OwnedEvent, session: Session) -> EventProgress:
    return await service.get_progress(session, event.id)


@router.get(
    "/events/{event_id}/progress/stream",
    response_class=StreamingResponse,
    responses={200: {"content": {"text/event-stream": {}}}},
)
async def event_progress_stream(
    request: Request,
    event: OwnedEvent,
    session: Session,
    redis: Annotated[Redis, Depends(get_redis)],
) -> StreamingResponse:
    """Live photo counts as Server-Sent Events: one `progress` event per change."""
    pubsub = redis.pubsub()
    await pubsub.subscribe(progress_channel(event.id))  # subscribe first: miss nothing
    first = await service.get_progress(session, event.id)
    # Hand the database connection back to the pool now. The stream may stay open
    # for hours, and it must not hold one of our few connections all that time.
    await session.commit()
    return StreamingResponse(
        stream_progress(pubsub, first, request.is_disconnected),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/events/{event_id}/stats", response_model=EventStats)
async def event_stats(event: OwnedEvent, session: Session) -> EventStats:
    return await service.get_stats(session, event.id)


# --- Attendees: no login, just the event's share code ------------------------


@public_router.get("/events/{share_code}", response_model=PublicEventOut)
async def public_event(share_code: str, session: Session) -> PublicEventOut:
    return await service.public_event_info(session, share_code)


@public_router.post(
    "/events/{share_code}/session",
    response_model=GuestSessionOut,
    status_code=201,
    dependencies=[Depends(guest_session_limit)],
)
async def start_guest_session(
    share_code: str, body: GuestSessionCreate, session: Session
) -> GuestSessionOut:
    """The attendee agreed to face matching: hand out a guest token for this event."""
    return await service.start_guest_session(session, share_code)
