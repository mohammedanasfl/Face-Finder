"""Face vectors in Qdrant.

Postgres is the source of truth; Qdrant holds a copy of every face vector, laid out
for fast "which faces look like this one?" searches. Each Qdrant point is:

    id:      the face's id (the same as faces.id in Postgres)
    vector:  512 numbers
    payload: {"event_id": "...", "photo_id": "..."}

If Qdrant's data were ever lost, it can be rebuilt from the `faces` table, which
keeps a copy of each vector.
"""

import uuid
from collections.abc import Sequence

import numpy as np
from qdrant_client import AsyncQdrantClient, models

from app.config import Settings
from app.faces.engine import EMBEDDING_SIZE

# Namespace for deterministic face ids (any fixed UUID works).
FACE_ID_NAMESPACE = uuid.UUID("5d0f3c1e-6a4b-4e8e-9a3e-0c9b6f2d7a11")


def face_id(photo_id: uuid.UUID, index: int) -> uuid.UUID:
    """The same photo and face position always give the same id.

    So if a photo is processed twice (a worker crashed halfway), the second run
    overwrites the same Qdrant points instead of creating duplicates.
    """
    return uuid.uuid5(FACE_ID_NAMESPACE, f"{photo_id}:{index}")


def make_client(settings: Settings) -> AsyncQdrantClient:
    api_key = settings.qdrant_api_key.get_secret_value() if settings.qdrant_api_key else None
    return AsyncQdrantClient(url=settings.qdrant_url, api_key=api_key, timeout=10)


async def ensure_collection(client: AsyncQdrantClient, name: str) -> None:
    """Create the collection and its indexes if they don't exist yet. Safe to repeat."""
    if not await client.collection_exists(name):
        await client.create_collection(
            collection_name=name,
            vectors_config=models.VectorParams(
                size=EMBEDDING_SIZE, distance=models.Distance.COSINE
            ),
            # Every search is inside ONE event, so build a small search graph per
            # event (payload_m) instead of one big graph across all events (m=0).
            hnsw_config=models.HnswConfigDiff(m=0, payload_m=16),
            # Keep a 1-byte-per-number copy of each vector in RAM (4x smaller) for
            # fast searching; full-precision vectors stay on disk to re-check scores.
            quantization_config=models.ScalarQuantization(
                scalar=models.ScalarQuantizationConfig(
                    type=models.ScalarType.INT8, quantile=0.99, always_ram=True
                )
            ),
            on_disk_payload=True,
        )
    # is_tenant=True tells Qdrant to store each event's points together on disk.
    await client.create_payload_index(
        name,
        "event_id",
        models.KeywordIndexParams(type=models.KeywordIndexType.KEYWORD, is_tenant=True),
    )
    await client.create_payload_index(name, "photo_id", models.PayloadSchemaType.KEYWORD)


def _match(field: str, value: uuid.UUID) -> models.FieldCondition:
    return models.FieldCondition(key=field, match=models.MatchValue(value=str(value)))


async def replace_photo_faces(
    client: AsyncQdrantClient,
    collection: str,
    event_id: uuid.UUID,
    photo_id: uuid.UUID,
    faces: Sequence[tuple[uuid.UUID, np.ndarray]],
) -> None:
    """Make Qdrant hold exactly these faces for the photo (id, vector pairs)."""
    # Remove what an earlier attempt may have left (it might have found more faces).
    await client.delete(
        collection,
        points_selector=models.FilterSelector(
            filter=models.Filter(must=[_match("photo_id", photo_id)])
        ),
        wait=True,
    )
    if faces:
        await client.upsert(
            collection,
            points=[
                models.PointStruct(
                    id=str(face_id),
                    vector=vector.tolist(),
                    payload={"event_id": str(event_id), "photo_id": str(photo_id)},
                )
                for face_id, vector in faces
            ],
            wait=True,  # return only once the points are saved
        )


async def delete_event_faces(
    client: AsyncQdrantClient, collection: str, event_id: uuid.UUID
) -> None:
    await client.delete(
        collection,
        points_selector=models.FilterSelector(
            filter=models.Filter(must=[_match("event_id", event_id)])
        ),
        wait=True,
    )


async def search_photos(
    client: AsyncQdrantClient,
    collection: str,
    event_id: uuid.UUID,
    vector: np.ndarray,
    *,
    min_similarity: float,
    max_photos: int,
) -> list[tuple[uuid.UUID, float]]:
    """Photos of this event with a face similar to `vector`, best match first.

    group_by="photo_id" returns each photo once (its best-matching face), and
    score_threshold returns every match above the line, not just a "top 10".
    """
    result = await client.query_points_groups(
        collection,
        group_by="photo_id",
        query=vector.tolist(),
        query_filter=models.Filter(must=[_match("event_id", event_id)]),
        limit=max_photos,
        group_size=1,
        score_threshold=min_similarity,
        with_payload=False,
        # Re-check the top candidates with the full-precision vectors, so the
        # 1-byte copies don't push a borderline match over or under the line.
        search_params=models.SearchParams(
            quantization=models.QuantizationSearchParams(rescore=True, oversampling=2.0)
        ),
    )
    return [
        (uuid.UUID(str(group.id)), group.hits[0].score) for group in result.groups if group.hits
    ]
