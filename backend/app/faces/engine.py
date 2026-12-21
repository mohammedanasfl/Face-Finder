"""The face engine: finds faces in a photo and turns each into 512 numbers.

Two faces of the same person give vectors pointing in nearly the same direction
(cosine similarity close to 1); different people give vectors far apart.

`FaceEngine` is an interface ("Protocol"): any class with a matching `detect`
method can be used. There are two:
  * InsightFaceEngine: the real model (SCRFD detector + ArcFace recognizer).
  * FakeFaceEngine:    instant and predictable, so the tests need no model files.
`load_engine()` picks one based on the FACE_ENGINE setting.
"""

from dataclasses import dataclass
from typing import Protocol

import numpy as np

from app.config import Settings
from app.faces.images import DecodedImage

EMBEDDING_SIZE = 512


class NoFaceFoundError(Exception):
    pass


@dataclass
class DetectedFace:
    # Bounding box in pixels of the ORIGINAL photo (not the shrunk copy).
    x1: int
    y1: int
    x2: int
    y2: int
    score: float  # how sure the detector is that this is a face, 0..1
    embedding: np.ndarray  # 512 float32 numbers, length 1 ("normalized")

    @property
    def area(self) -> int:
        return (self.x2 - self.x1) * (self.y2 - self.y1)


class FaceEngine(Protocol):
    def detect(self, image: DecodedImage) -> list[DetectedFace]:
        """Every face in the image. Slow (CPU work): call it from a thread."""
        ...


def biggest_face(faces: list[DetectedFace]) -> DetectedFace:
    """For a selfie: the person holding the camera has the biggest face."""
    if not faces:
        raise NoFaceFoundError("No face found. Try a clearer, well-lit photo of your face.")
    return max(faces, key=lambda face: face.area)


def to_original_coordinates(
    box: tuple[float, float, float, float], image: DecodedImage
) -> tuple[int, int, int, int]:
    """Scale a box from the shrunk image back to the original, clamped to its edges."""
    x1, y1, x2, y2 = (value / image.scale for value in box)
    return (
        max(0, int(x1)),
        max(0, int(y1)),
        min(image.width, round(x2)),
        min(image.height, round(y2)),
    )


def load_engine(settings: Settings) -> FaceEngine:
    if settings.face_engine == "fake":
        from app.faces.fake_engine import FakeFaceEngine

        return FakeFaceEngine()

    # Imported only here: the real model needs the optional "ml" packages.
    from app.faces.insightface_engine import InsightFaceEngine

    return InsightFaceEngine(settings)
