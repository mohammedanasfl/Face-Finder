"""Event logic: create, list, update, share links, guest sessions, progress, stats."""

import json
import secrets
import uuid
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.models import User
from app.auth.security import create_guest_token
from app.common.errors import not_found
from app.config import get_settings
from app.events.models import Event, EventStatus, GuestSession
from app.events.schemas import (
    EventCreate,
    EventOut,
    EventPage,
    EventProgress,
    EventStats,
    EventUpdate,
    GuestSessionOut,
    PublicEventOut,
)
from app.photos.models import Photo, PhotoStatus


def new_share_code() -> str:
    # 12 URL-safe characters = 72 random bits: impossible to guess.
    return secrets.token_urlsafe(9)


async def create_event(session: AsyncSession, owner: User, data: EventCreate) -> Event:
    event = Event(
        owner_id=owner.id,
        name=data.name,
        share_code=new_share_code(),
        delete_after=data.delete_after,
    )
    session.add(event)
    await session.flush()
    return event


async def list_events(
    session: AsyncSession, owner: User, cursor: uuid.UUID | None, limit: int
) -> EventPage:
    """Newest first, one page at a time.

    Cursor pagination: instead of OFFSET (which gets slower page after page and
    skips or repeats rows when new ones arrive), we ask for "rows older than the
    last one you saw". uuidv7 ids sort by creation time, so the id is the cursor.
    """
    query = (
        select(Event)
        .where(Event.owner_id == owner.id)
        .order_by(Event.id.desc())
        .limit(limit + 1)  # one extra row tells us whether another page exists
    )
    if cursor is not None:
        query = query.where(Event.id < cursor)
    rows = list(await session.scalars(query))
    has_more = len(rows) > limit
    items = rows[:limit]
    return EventPage(
        items=[EventOut.model_validate(event) for event in items],
        next_cursor=items[-1].id if has_more else None,
    )


async def get_owned_event(session: AsyncSession, owner: User, event_id: uuid.UUID) -> Event:
    """The event, if it belongs to this admin.

    Someone else's event gets the same 404 as a missing one, so admins can't
    discover which event ids exist.
    """
    event = await session.get(Event, event_id)
    if event is None or event.owner_id != owner.id:
        raise not_found("Event")
    return event


async def update_event(session: AsyncSession, event: Event, data: EventUpdate) -> Event:
    for field, value in data.model_dump(exclude_unset=True).items():
        setattr(event, field, value)
    await session.flush()
    await session.refresh(event)  # reload updated_at set by Postgres
    return event


async def schedule_deletion(session: AsyncSession, event: Event) -> Event:
    """Archive the event now. The worker deletes its data (vectors, files, rows) later.

    Deleting thousands of files and vectors can take minutes, far longer than an
    HTTP request should, so the endpoint answers 202 Accepted straight away.
    """
    event.status = EventStatus.ARCHIVED
    event.delete_after = date.today()
    await session.flush()
    return event


async def rotate_share_code(session: AsyncSession, event: Event) -> Event:
    """Give the event a new link. The old link stops working immediately."""
    event.share_code = new_share_code()
    await session.flush()
    return event


async def get_progress(session: AsyncSession, event_id: uuid.UUID) -> EventProgress:
    """Count photos per status in a single query.

    COUNT(*) FILTER (WHERE ...) counts only the rows matching its condition, so one
    pass over the event's photos gives every number at once.
    """
    columns = [
        func.count().filter(Photo.status == status).label(status.value) for status in PhotoStatus
    ]
    row = (await session.execute(select(*columns).where(Photo.event_id == event_id))).one()
    counts = row._asdict()
    return EventProgress(**counts, total=sum(counts.values()))


# One statement = one consistent snapshot. Even at the default READ COMMITTED
# isolation level, every part of a single query sees the same data, so these
# numbers always add up. (Several separate queries would need REPEATABLE READ.)
STATS_SQL = text("""
WITH counts AS (
    SELECT count(*)                                   AS photos,
           count(*) FILTER (WHERE status = 'indexed') AS indexed,
           count(*) FILTER (WHERE status = 'failed')  AS failed,
           coalesce(sum(face_count), 0)               AS faces
    FROM photos
    WHERE event_id = :event_id
),
per_hour AS (
    SELECT date_trunc('hour', created_at) AS hour, count(*) AS uploaded
    FROM photos
    WHERE event_id = :event_id
    GROUP BY 1
),
timeline AS (
    -- Window function: a running total of uploads, hour by hour.
    SELECT hour, uploaded, sum(uploaded) OVER (ORDER BY hour) AS running_total
    FROM per_hour
)
SELECT c.photos,
       c.indexed,
       c.failed,
       c.faces,
       round(c.faces::numeric / nullif(c.indexed, 0), 2) AS avg_faces_per_photo,
       coalesce(
           (SELECT json_agg(json_build_object(
                       'hour', hour, 'uploaded', uploaded, 'running_total', running_total)
                       ORDER BY hour)
            FROM timeline),
           '[]'::json
       ) AS timeline
FROM counts c
""")


async def get_stats(session: AsyncSession, event_id: uuid.UUID) -> EventStats:
    row = (await session.execute(STATS_SQL, {"event_id": event_id})).mappings().one()
    timeline = row["timeline"]
    return EventStats(
        photos=row["photos"],
        indexed=row["indexed"],
        failed=row["failed"],
        faces=row["faces"],
        avg_faces_per_photo=row["avg_faces_per_photo"],
        timeline=json.loads(timeline) if isinstance(timeline, str) else timeline,
    )


# --- Attendee side ------------------------------------------------------------


async def get_published_event(session: AsyncSession, share_code: str) -> Event:
    event = await session.scalar(select(Event).where(Event.share_code == share_code))
    if event is None or event.status != EventStatus.PUBLISHED:
        raise not_found("Event")
    return event


async def public_event_info(session: AsyncSession, share_code: str) -> PublicEventOut:
    event = await get_published_event(session, share_code)
    searchable = await session.scalar(
        select(func.count())
        .select_from(Photo)
        .where(Photo.event_id == event.id, Photo.status == PhotoStatus.INDEXED)
    )
    return PublicEventOut(name=event.name, searchable_photos=searchable or 0)


async def start_guest_session(session: AsyncSession, share_code: str) -> GuestSessionOut:
    """Record the attendee's consent and give them a guest token for this event."""
    event = await get_published_event(session, share_code)
    ttl = get_settings().guest_token_ttl_s
    guest = GuestSession(event_id=event.id, expires_at=datetime.now(UTC) + timedelta(seconds=ttl))
    session.add(guest)
    await session.flush()
    return GuestSessionOut(
        guest_token=create_guest_token(guest.id, event.id, ttl),
        expires_in=ttl,
        event_name=event.name,
    )
