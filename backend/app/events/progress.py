"""Live progress for the admin dashboard, with Redis pub/sub and Server-Sent Events.

  1. When a worker finishes a photo, it counts the event's photos per status and
     PUBLISHes the numbers on the Redis channel  event:<id>:progress
  2. The dashboard keeps one HTTP request open (`/events/{id}/progress/stream`).
     The API SUBSCRIBEs to that channel and forwards every message to the browser
     as a Server-Sent Event.

Pub/sub doesn't store anything: a message nobody is listening to is simply lost.
That's fine here, because every message carries the full counts, not a change.

Browsers' built-in EventSource can't send an Authorization header, so the
frontend reads the stream with fetch() instead (we'll use a small helper library).
"""

import json
import logging
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable

from redis.asyncio import Redis
from redis.asyncio.client import PubSub
from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession

from app.events.schemas import EventProgress
from app.events.service import get_progress

log = logging.getLogger(__name__)
KEEP_ALIVE_S = 15  # a comment line this often stops proxies closing an idle stream


def progress_channel(event_id: uuid.UUID) -> str:
    return f"event:{event_id}:progress"


async def publish_progress(redis: Redis, session: AsyncSession, event_id: uuid.UUID) -> None:
    progress = await get_progress(session, event_id)
    try:
        await redis.publish(progress_channel(event_id), progress.model_dump_json())
    except RedisError:
        log.warning("Could not publish progress for event %s", event_id)


def server_sent_event(data: str, event: str = "progress") -> str:
    # The SSE format: "event:" and "data:" lines, then a blank line.
    return f"event: {event}\ndata: {data}\n\n"


async def stream_progress(
    pubsub: PubSub,
    first: EventProgress,
    is_disconnected: Callable[[], Awaitable[bool]],
) -> AsyncIterator[str]:
    """Yield SSE text: the current counts first, then every update, until the
    browser goes away. `pubsub` must already be subscribed to the event's channel
    (subscribing before reading `first` means no update can slip in between)."""
    try:
        yield server_sent_event(first.model_dump_json())
        while not await is_disconnected():
            message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=KEEP_ALIVE_S)
            if message is None:
                yield ": keep-alive\n\n"  # lines starting with ":" are comments
            else:
                data = message["data"]
                yield server_sent_event(data if isinstance(data, str) else json.dumps(data))
    finally:
        await pubsub.aclose()
