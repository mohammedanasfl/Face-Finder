"""Checks with the REAL face model, using the sample photos that ship with InsightFace.

Skipped automatically when the model isn't downloaded (run `make models` first), so
CI and new contributors aren't forced to download 280 MB.
"""

import io
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageEnhance

from app.config import get_settings
from app.faces.engine import FaceEngine, biggest_face
from app.faces.images import decode_image
from app.faces.runner import FaceRunner

settings = get_settings()
MODEL_DIR = Path(settings.face_model_root).expanduser() / "models" / settings.face_model_name

pytestmark = pytest.mark.skipif(
    not MODEL_DIR.is_dir(), reason="face model not downloaded (run `make models`)"
)


@pytest.fixture(scope="module")
def engine() -> FaceEngine:
    from app.faces.insightface_engine import InsightFaceEngine

    return InsightFaceEngine(settings)


def sample(name: str) -> bytes:
    import insightface

    return (Path(insightface.__file__).parent / "data" / "images" / name).read_bytes()


def as_jpeg(image: Image.Image, quality: int = 70) -> bytes:
    buffer = io.BytesIO()
    image.convert("RGB").save(buffer, "JPEG", quality=quality)
    return buffer.getvalue()


def test_finds_every_face_in_a_group_photo(engine: FaceEngine) -> None:
    faces = engine.detect(decode_image(sample("t1.jpg"), settings.max_image_side_px))
    assert len(faces) == 6
    assert all(face.score > 0.8 for face in faces)
    assert all(abs(float(np.linalg.norm(face.embedding)) - 1) < 1e-3 for face in faces)


def test_an_edited_crop_matches_only_the_same_person(engine: FaceEngine) -> None:
    group_bytes = sample("t1.jpg")
    faces = engine.detect(decode_image(group_bytes, settings.max_image_side_px))
    target = faces[0]

    # A "selfie": that person's face cropped, enlarged, brighter, recompressed.
    margin = target.x2 - target.x1
    photo = Image.open(io.BytesIO(group_bytes))
    crop = photo.crop(
        (target.x1 - margin, target.y1 - margin, target.x2 + margin, target.y2 + margin)
    )
    crop = ImageEnhance.Brightness(crop.resize((crop.width * 3, crop.height * 3))).enhance(1.3)
    selfie = biggest_face(engine.detect(decode_image(as_jpeg(crop), settings.max_image_side_px)))

    similarities = [float(np.dot(selfie.embedding, face.embedding)) for face in faces]
    threshold = settings.search_similarity_threshold
    assert similarities[0] > threshold + 0.3  # clearly the same person
    assert all(s < threshold - 0.1 for s in similarities[1:])  # clearly not the others


def test_close_up_selfies_are_found_with_the_border_retry(engine: FaceEngine) -> None:
    close_up = sample("Tom_Hanks_54745.png")  # 112x112: the face fills the picture
    assert engine.detect(decode_image(close_up, settings.max_image_side_px)) == []

    runner = FaceRunner(engine, settings.max_image_side_px, parallel=1)
    try:
        _, faces = runner._analyze(close_up, selfie=True)
    finally:
        runner.close()
    assert len(faces) == 1
