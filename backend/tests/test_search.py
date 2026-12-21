"""Tests for the attendee's selfie search, its cache, and the live progress stream."""

import asyncio
import json
import uuid

import pytest
from httpx import AsyncClient
from qdrant_client import AsyncQdrantClient
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.models import User
from app.config import get_settings
from app.events.models import Event, EventStatus
from app.events.progress import progress_channel, stream_progress
from app.events.schemas import EventProgress
from app.faces.fake_engine import make_test_image, person_vector
from app.faces.vector_store import face_id, replace_photo_faces
from app.photos.models import Photo, PhotoStatus
from tests.conftest import make_event

pytestmark = pytest.mark.usefixtures("bucket")


async def indexed_photo(
    session: AsyncSession, qdrant: AsyncQdrantClient, event: Event, people: list[int]
) -> Photo:
    """A photo as the worker leaves it: indexed in Postgres, vectors in Qdrant."""
    photo = Photo(
        event_id=event.id,
        storage_key=f"events/{event.id}/{uuid.uuid4()}.png",
        original_filename="party.png",
        content_type="image/png",
        status=PhotoStatus.INDEXED,
        face_count=len(people),
        width=100 * len(people),
        height=100,
    )
    session.add(photo)
    await session.flush()
    vectors = [(face_id(photo.id, i), person_vector(p)) for i, p in enumerate(people)]
    await replace_photo_faces(qdrant, get_settings().qdrant_collection, event.id, photo.id, vectors)
    return photo


@pytest.fixture
async def event(session: AsyncSession, admin: User) -> Event:
    event = await make_event(session, admin)
    event.status = EventStatus.PUBLISHED
    await session.flush()
    return event


async def guest_headers(client: AsyncClient, event: Event) -> dict[str, str]:
    response = await client.post(
        f"/api/v1/public/events/{event.share_code}/session", json={"consent": True}
    )
    return {"Authorization": f"Bearer {response.json()['guest_token']}"}


def selfie(people: list[int | None]) -> dict[str, tuple[str, bytes, str]]:
    return {"selfie": ("me.png", make_test_image(people), "image/png")}


async def test_search_returns_every_photo_i_am_in(
    client: AsyncClient, session: AsyncSession, qdrant: AsyncQdrantClient, event: Event
) -> None:
    with_me = await indexed_photo(session, qdrant, event, [3, 8])
    me_again = await indexed_photo(session, qdrant, event, [3])
    await indexed_photo(session, qdrant, event, [8])  # a friend, alone
    headers = await guest_headers(client, event)

    response = await client.post("/api/v1/public/search", files=selfie([3]), headers=headers)

    assert response.status_code == 200, response.text
    body = response.json()
    assert {m["photo_id"] for m in body["matches"]} == {str(with_me.id), str(me_again.id)}
    assert all(m["view_url"].startswith("http") for m in body["matches"])
    assert body["cached"] is False


async def test_same_selfie_again_comes_from_the_cache_until_new_faces_arrive(
    client: AsyncClient, session: AsyncSession, qdrant: AsyncQdrantClient, event: Event
) -> None:
    await indexed_photo(session, qdrant, event, [5])
    headers = await guest_headers(client, event)

    first = await client.post("/api/v1/public/search", files=selfie([5]), headers=headers)
    second = await client.post("/api/v1/public/search", files=selfie([5]), headers=headers)
    assert (first.json()["cached"], second.json()["cached"]) == (False, True)

    # The worker indexes a new photo and bumps index_version: the cache goes stale.
    await indexed_photo(session, qdrant, event, [5])
    event.index_version += 1
    await session.flush()
    third = await client.post("/api/v1/public/search", files=selfie([5]), headers=headers)
    assert third.json()["cached"] is False
    assert len(third.json()["matches"]) == 2


async def test_selfie_problems_get_clear_errors(client: AsyncClient, event: Event) -> None:
    headers = await guest_headers(client, event)

    no_face = await client.post("/api/v1/public/search", files=selfie([None]), headers=headers)
    assert no_face.status_code == 422
    assert "No face found" in no_face.json()["detail"]

    not_image = await client.post(
        "/api/v1/public/search",
        files={"selfie": ("me.txt", b"hello", "text/plain")},
        headers=headers,
    )
    assert not_image.status_code == 415


async def test_search_needs_a_guest_token(client: AsyncClient, auth: dict[str, str]) -> None:
    assert (await client.post("/api/v1/public/search", files=selfie([1]))).status_code == 401
    # An admin token is not a guest token.
    admin_try = await client.post("/api/v1/public/search", files=selfie([1]), headers=auth)
    assert admin_try.status_code == 401


async def test_unpublished_events_cannot_be_searched(
    client: AsyncClient, session: AsyncSession, event: Event
) -> None:
    headers = await guest_headers(client, event)
    event.status = EventStatus.DRAFT
    await session.flush()

    response = await client.post("/api/v1/public/search", files=selfie([1]), headers=headers)
    assert response.status_code == 404


async def test_each_guest_is_rate_limited(client: AsyncClient, event: Event) -> None:
    headers = await guest_headers(client, event)
    statuses = [
        (await client.post("/api/v1/public/search", files=selfie([1]), headers=headers)).status_code
        for _ in range(11)
    ]
    assert statuses[:10] == [200] * 10
    assert statuses[10] == 429


async def test_drive_import_answers_503_when_not_set_up(
    client: AsyncClient, auth: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "google_api_key", None)
    event = (await client.post("/api/v1/events", json={"name": "x"}, headers=auth)).json()
    response = await client.post(
        f"/api/v1/events/{event['id']}/imports/drive",
        json={"folder": "1AbCdEfGhIjKlMnOp"},
        headers={**auth, "Idempotency-Key": str(uuid.uuid4())},
    )
    assert response.status_code == 503


async def test_progress_stream_sends_counts_then_live_updates(redis: Redis) -> None:
    event_id = uuid.uuid4()
    pubsub = redis.pubsub()
    await pubsub.subscribe(progress_channel(event_id))
    first = EventProgress(awaiting_upload=0, queued=2, processing=0, indexed=0, failed=0, total=2)
    update = first.model_copy(update={"queued": 1, "indexed": 1})

    async def never_disconnected() -> bool:
        return False

    stream = stream_progress(pubsub, first, never_disconnected)
    received = [await anext(stream)]
    await redis.publish(progress_channel(event_id), update.model_dump_json())
    while len(received) < 2 or received[-1].startswith(":"):
        received.append(await asyncio.wait_for(anext(stream), timeout=20))
    await stream.aclose()

    assert received[0].startswith("event: progress\ndata: ")
    last = json.loads(received[-1].split("data: ", 1)[1])
    assert (last["queued"], last["indexed"]) == (1, 1)
