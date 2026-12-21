"""A stand-in face engine for tests: no model files, instant, predictable.

Test pictures are drawn by `make_test_image([7, 3])`: a row of 100x100 squares,
one per "person". A square's gray level says which person it is; black means
nobody. The fake engine reads the squares back and gives every person their own
fixed vector, so the same person in two photos matches and different people
don't, just like the real model.
"""

import io

import numpy as np
from PIL import Image

from app.faces.engine import EMBEDDING_SIZE, DetectedFace, to_original_coordinates
from app.faces.images import DecodedImage

TILE = 100


def person_gray_level(person: int) -> int:
    if not 0 <= person < 12:
        raise ValueError("the fake engine supports people 0 to 11")
    return 20 + person * 20


def person_vector(person: int) -> np.ndarray:
    vector = np.random.default_rng(person).standard_normal(EMBEDDING_SIZE).astype(np.float32)
    return vector / np.linalg.norm(vector)


def make_test_image(people: list[int | None], fmt: str = "PNG") -> bytes:
    """A picture with one square per entry; None leaves an empty (black) square."""
    image = Image.new("L", (TILE * max(1, len(people)), TILE), color=0)
    for position, person in enumerate(people):
        if person is not None:
            gray = person_gray_level(person)
            image.paste(gray, (position * TILE, 0, (position + 1) * TILE, TILE))
    buffer = io.BytesIO()
    image.convert("RGB").save(buffer, format=fmt)
    return buffer.getvalue()


class FakeFaceEngine:
    def detect(self, image: DecodedImage) -> list[DetectedFace]:
        height, width = image.pixels.shape[:2]
        tile = height  # squares stay square however much the image was shrunk
        faces = []
        for position in range(width // tile):
            gray = int(image.pixels[tile // 2, position * tile + tile // 2, 0])
            if gray < 10:
                continue  # an empty square
            person = round((gray - 20) / 20)
            x1, y1, x2, y2 = to_original_coordinates(
                (position * tile, 0, (position + 1) * tile, tile), image
            )
            faces.append(
                DetectedFace(
                    x1=x1, y1=y1, x2=x2, y2=y2, score=0.99, embedding=person_vector(person)
                )
            )
        return faces
