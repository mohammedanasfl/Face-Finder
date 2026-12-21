"""What the event endpoints accept and return."""

import uuid
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.events.models import EventStatus


class EventCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    delete_after: date | None = None


class EventUpdate(BaseModel):
    """Only the fields you send are changed."""

    name: str | None = Field(default=None, min_length=1, max_length=200)
    # Archiving happens through DELETE, so it can't be set here.
    status: Literal["draft", "published"] | None = None
    delete_after: date | None = None


class EventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    status: EventStatus
    share_code: str
    delete_after: date | None
    created_at: datetime


class EventPage(BaseModel):
    items: list[EventOut]
    # Pass this as ?cursor=... to get the next page; null means no more pages.
    next_cursor: uuid.UUID | None


class EventProgress(BaseModel):
    """How many of the event's photos are in each state."""

    awaiting_upload: int
    queued: int
    processing: int
    indexed: int
    failed: int
    total: int


class TimelinePoint(BaseModel):
    hour: datetime
    uploaded: int
    running_total: int


class EventStats(BaseModel):
    photos: int
    indexed: int
    failed: int
    faces: int
    avg_faces_per_photo: float | None
    timeline: list[TimelinePoint]  # photos added per hour, plus the running total


class PublicEventOut(BaseModel):
    """What anyone with the link may see before agreeing to face matching."""

    name: str
    searchable_photos: int


class GuestSessionCreate(BaseModel):
    # Must be exactly `true`: we never process a selfie without explicit consent.
    consent: Literal[True]


class GuestSessionOut(BaseModel):
    guest_token: str
    expires_in: int
    event_name: str
