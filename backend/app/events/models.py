"""Tables for events and the attendees' guest sessions."""

import enum
import uuid
from datetime import date, datetime

from sqlalchemy import Date, DateTime, ForeignKey, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.common.models import status_column
from app.database import UUID_V7, Base, Timestamps


class EventStatus(enum.StrEnum):
    DRAFT = "draft"  # admin is still uploading; attendees can't search yet
    PUBLISHED = "published"  # the share link works
    ARCHIVED = "archived"  # read-only; scheduled for deletion


class Event(Timestamps, Base):
    __tablename__ = "events"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, server_default=UUID_V7)
    # RESTRICT: an admin who still owns events can't be deleted by accident.
    owner_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), index=True
    )
    name: Mapped[str] = mapped_column(String(200))
    # The random code in the attendee link (https://.../e/<share_code>).
    # Rotating it turns old links off.
    share_code: Mapped[str] = mapped_column(String(32), unique=True)
    status: Mapped[EventStatus] = status_column(EventStatus, server_default=EventStatus.DRAFT)
    # Goes up by one every time new faces are indexed. Cached search results
    # include it in their key, so they go stale automatically.
    index_version: Mapped[int] = mapped_column(Integer, server_default="0")
    # Everything about this event (photos, faces, vectors) is deleted after this day.
    delete_after: Mapped[date | None] = mapped_column(Date)


class GuestSession(Base):
    """An attendee who opened the event link and agreed to face matching.

    The attendee's guest token points at this row, which is also our record that
    they gave consent before we processed their selfie.
    """

    __tablename__ = "guest_sessions"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, server_default=UUID_V7)
    event_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("events.id", ondelete="CASCADE"), index=True
    )
    consented_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
