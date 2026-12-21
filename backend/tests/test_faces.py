"""Tests for reading images, the fake face engine and the Qdrant vector store."""

import io
import uuid

import numpy as np
import pytest
from PIL import Image
from qdrant_client import AsyncQdrantClient

from app.config import get_settings
from app.faces.engine import NoFaceFoundError, biggest_face
from app.faces.fake_engine import FakeFaceEngine, make_test_image, person_vector
from app.faces.images import InvalidImageError, decode_image
from app.faces.vector_store import (
    delete_event_faces,
    face_id,
    replace_photo_faces,
    search_photos,
)

COLLECTION = get_settings().qdrant_collection


def test_phone_photos_stored_sideways_are_turned_upright() -> None:
    picture = Image.new("RGB", (400, 300), "white")  # stored landscape...
    exif = Image.Exif()
    exif[0x0112] = 6  # ...with "rotate 90 degrees" in its EXIF data, like a phone does
    buffer = io.BytesIO()
    picture.save(buffer, "JPEG", exif=exif)

    image = decode_image(buffer.getvalue(), max_side=2048)
    assert (image.width, image.height) == (300, 400)  # portrait, as the person saw it
    assert image.pixels.shape == (400, 300, 3)


def test_big_photos_are_shrunk_but_boxes_use_original_pixels() -> None:
    image = decode_image(make_test_image([1, None, 2]), max_side=150)  # 300x100 photo
    assert image.pixels.shape[1] == 150
    assert image.scale == 0.5

    faces = FakeFaceEngine().detect(image)
    assert [(f.x1, f.x2) for f in faces] == [(0, 100), (200, 300)]


def test_heic_photos_can_be_read() -> None:
    try:
        heic = make_test_image([4], fmt="HEIF")
    except (KeyError, OSError):
        pytest.skip("this pillow-heif build can't write HEIC files")
    assert len(FakeFaceEngine().detect(decode_image(heic, 2048))) == 1


def test_files_that_are_not_images_are_rejected() -> None:
    with pytest.raises(InvalidImageError):
        decode_image(b"definitely not a picture", max_side=2048)


def test_selfie_uses_the_biggest_face() -> None:
    faces = FakeFaceEngine().detect(decode_image(make_test_image([5]), 2048))
    small = type(faces[0])(x1=0, y1=0, x2=10, y2=10, score=0.9, embedding=person_vector(1))
    assert biggest_face([small, faces[0]]) is faces[0]
    with pytest.raises(NoFaceFoundError):
        biggest_face([])


def test_same_person_is_similar_different_people_are_not() -> None:
    same = float(np.dot(person_vector(3), person_vector(3)))
    different = float(np.dot(person_vector(3), person_vector(4)))
    assert same == pytest.approx(1.0)
    assert abs(different) < 0.2


def test_face_ids_are_deterministic() -> None:
    photo = uuid.uuid4()
    assert face_id(photo, 0) == face_id(photo, 0)
    assert face_id(photo, 0) != face_id(photo, 1)


async def index(
    qdrant: AsyncQdrantClient, event_id: uuid.UUID, photo_id: uuid.UUID, people: list[int]
) -> None:
    faces = [(face_id(photo_id, i), person_vector(p)) for i, p in enumerate(people)]
    await replace_photo_faces(qdrant, COLLECTION, event_id, photo_id, faces)


async def test_search_finds_every_photo_of_a_person_once(qdrant: AsyncQdrantClient) -> None:
    event = uuid.uuid4()
    group_photo, portrait, someone_else = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    await index(qdrant, event, group_photo, [1, 2, 3])
    await index(qdrant, event, portrait, [2])
    await index(qdrant, event, someone_else, [7])

    hits = await search_photos(
        qdrant, COLLECTION, event, person_vector(2), min_similarity=0.35, max_photos=100
    )
    assert {photo for photo, _ in hits} == {group_photo, portrait}
    assert all(score > 0.99 for _, score in hits)


async def test_search_never_crosses_events(qdrant: AsyncQdrantClient) -> None:
    mine, other = uuid.uuid4(), uuid.uuid4()
    await index(qdrant, other, uuid.uuid4(), [5])

    hits = await search_photos(
        qdrant, COLLECTION, mine, person_vector(5), min_similarity=0.35, max_photos=100
    )
    assert hits == []


async def test_reprocessing_a_photo_replaces_its_faces(qdrant: AsyncQdrantClient) -> None:
    event, photo = uuid.uuid4(), uuid.uuid4()
    await index(qdrant, event, photo, [1, 2])
    await index(qdrant, event, photo, [1])  # the second run found one face fewer

    found_2 = await search_photos(
        qdrant, COLLECTION, event, person_vector(2), min_similarity=0.35, max_photos=10
    )
    assert found_2 == []


async def test_deleting_an_event_removes_its_vectors(qdrant: AsyncQdrantClient) -> None:
    event = uuid.uuid4()
    await index(qdrant, event, uuid.uuid4(), [6])
    await delete_event_faces(qdrant, COLLECTION, event)

    hits = await search_photos(
        qdrant, COLLECTION, event, person_vector(6), min_similarity=0.35, max_photos=10
    )
    assert hits == []
