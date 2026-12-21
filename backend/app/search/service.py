"""Selfie search: "show me every photo of this event that I'm in".

  1. Find the biggest face in the selfie and turn it into 512 numbers.
  2. Ask Qdrant for this event's faces that are similar enough, one result per photo.
  3. Look the photos up in Postgres (the source of truth: a photo deleted a moment
     ago is dropped here) and attach temporary view links.

Cache: step 1 and 2 are the slow part, and people often search twice (reloading
the page, trying the same selfie). So we keep the answer in Redis for 10 minutes,
under a key made of:
    event id + the event's index_version + SHA-256 of the selfie
When new faces are indexed, the worker raises index_version, so the old cached
answers are simply never looked up again (and expire on their own). No code has to
remember to "clear the cache": the key changes instead.

Privacy: the selfie is only held in memory while we compute. It is never saved,
and the cache keeps only photo ids and scores.
"""

import hashlib
import json
import logging
import uuid

from qdrant_client import AsyncQdrantClient
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.errors import AppError, not_found
from app.config import get_settings
from app.events.models import Event, EventStatus
from app.faces.engine import NoFaceFoundError, biggest_face
from app.faces.images import InvalidImageError
from app.faces.runner import FaceRunner
from app.faces.vector_store import search_photos
from app.photos import storage
from app.photos.models import Photo, PhotoStatus
from app.search.schemas import PhotoMatch, SearchResponse

log = logging.getLogger(__name__)


def cache_key(event: Event, selfie: bytes) -> str:
    return f"search:{event.id}:v{event.index_version}:{hashlib.sha256(selfie).hexdigest()}"


async def search_by_selfie(
    session: AsyncSession,
    redis: Redis,
    qdrant: AsyncQdrantClient,
    faces: FaceRunner,
    event_id: uuid.UUID,
    selfie: bytes,
) -> SearchResponse:
    settings = get_settings()
    event = await session.get(Event, event_id)
    if event is None or event.status != EventStatus.PUBLISHED:
        raise not_found("Event")

    key = cache_key(event, selfie)
    hits = await _read_cache(redis, key)
    cached = hits is not None
    if hits is None:
        try:
            _, detected = await faces.analyze(selfie, selfie=True)
            selfie_face = biggest_face(detected)
        except (InvalidImageError, NoFaceFoundError) as exc:
            raise AppError(422, str(exc)) from exc
        hits = await search_photos(
            qdrant,
            settings.qdrant_collection,
            event.id,
            selfie_face.embedding,
            min_similarity=settings.search_similarity_threshold,
            max_photos=settings.search_max_results,
        )
        await _write_cache(redis, key, hits, settings.search_cache_ttl_s)

    return SearchResponse(matches=await _to_matches(session, event.id, hits), cached=cached)


async def _to_matches(
    session: AsyncSession, event_id: uuid.UUID, hits: list[tuple[uuid.UUID, float]]
) -> list[PhotoMatch]:
    if not hits:
        return []
    scores = dict(hits)
    photos = await session.scalars(
        select(Photo).where(
            Photo.id.in_(scores),
            Photo.event_id == event_id,  # belt and braces: never leak another event's photo
            Photo.status == PhotoStatus.INDEXED,
        )
    )
    matches = [
        PhotoMatch(
            photo_id=photo.id,
            similarity=round(scores[photo.id], 4),
            view_url=storage.presigned_download_url(photo.storage_key),
            thumbnail_url=storage.presigned_download_url(storage.thumbnail_key(photo.storage_key)),
            download_url=storage.presigned_download_url(
                photo.storage_key, download_as=photo.original_filename
            ),
            width=photo.width,
            height=photo.height,
        )
        for photo in photos
    ]
    return sorted(matches, key=lambda match: match.similarity, reverse=True)


async def _read_cache(redis: Redis, key: str) -> list[tuple[uuid.UUID, float]] | None:
    try:
        raw = await redis.get(key)
    except RedisError:
        log.warning("search cache unavailable")  # search still works, just slower
        return None
    if raw is None:
        return None
    return [(uuid.UUID(photo_id), score) for photo_id, score in json.loads(raw)]


async def _write_cache(
    redis: Redis, key: str, hits: list[tuple[uuid.UUID, float]], ttl_s: int
) -> None:
    try:
        await redis.set(key, json.dumps([[str(pid), score] for pid, score in hits]), ex=ttl_s)
    except RedisError:
        log.warning("search cache unavailable")
