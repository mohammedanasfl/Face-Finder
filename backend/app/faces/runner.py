"""Runs the slow face model in background threads, a few at a time.

Why threads? Our code is async: one thread serves many requests by switching
between them whenever one waits (for the database, the network...). Face
detection doesn't wait, it computes, for a long time. Run directly, it would
freeze every other request. So we hand it to a small pool of worker threads.
(ONNX Runtime releases Python's GIL while it computes, so threads really do run
in parallel here.)

The pool's size limits how many photos are analysed at once. In the API we also
refuse new work when too many requests are already waiting (`max_waiting`): a fast
"busy, try again" (503) is better than every request slowing to a crawl.
"""

import asyncio
from concurrent.futures import ThreadPoolExecutor

import numpy as np

from app.common.errors import AppError
from app.faces.engine import DetectedFace, FaceEngine
from app.faces.images import DecodedImage, decode_image


def with_border(image: DecodedImage) -> DecodedImage:
    """The same picture with a gray border half its size on every side."""
    height, width = image.pixels.shape[:2]
    pad = max(height, width) // 2
    padded = np.pad(image.pixels, ((pad, pad), (pad, pad), (0, 0)), constant_values=128)
    return DecodedImage(pixels=padded, width=padded.shape[1], height=padded.shape[0], scale=1.0)


class FaceRunner:
    def __init__(
        self, engine: FaceEngine, max_side: int, parallel: int, max_waiting: int | None = None
    ) -> None:
        self.engine = engine
        self.max_side = max_side
        self.max_waiting = max_waiting
        self.waiting = 0
        self.pool = ThreadPoolExecutor(max_workers=parallel, thread_name_prefix="faces")

    async def analyze(
        self, data: bytes, *, selfie: bool = False
    ) -> tuple[DecodedImage, list[DetectedFace]]:
        """Decode the image and find its faces, without blocking the event loop.

        selfie=True adds a second try for close-ups (see _analyze).
        """
        if self.max_waiting is not None and self.waiting >= self.max_waiting:
            raise AppError(
                503,
                "The server is busy. Please try again in a moment.",
                headers={"Retry-After": "5"},
            )
        self.waiting += 1
        try:
            loop = asyncio.get_running_loop()
            return await loop.run_in_executor(self.pool, self._analyze, data, selfie)
        finally:
            self.waiting -= 1

    def _analyze(self, data: bytes, selfie: bool) -> tuple[DecodedImage, list[DetectedFace]]:
        image = decode_image(data, self.max_side)
        faces = self.engine.detect(image)
        if not faces and selfie:
            # The detector misses faces that fill the whole picture, as in a very
            # close selfie. A plain border around the image gives it room to work.
            # (The face boxes of this retry are not used, only the embedding.)
            faces = self.engine.detect(with_border(image))
        return image, faces

    def close(self) -> None:
        self.pool.shutdown(wait=False, cancel_futures=True)
