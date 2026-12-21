"""Turning uploaded bytes into an image the face model can read.

Uses Pillow, with the pillow-heif plugin so iPhone HEIC photos work too.
"""

import io
import warnings
from dataclasses import dataclass

import numpy as np
from PIL import Image, ImageOps
from pillow_heif import register_heif_opener

register_heif_opener()  # teach Pillow to open .heic files

# A photo this large (in pixels) is almost certainly a "decompression bomb": a
# small file that expands to gigabytes in memory. 100 megapixels is plenty.
Image.MAX_IMAGE_PIXELS = 100_000_000


class InvalidImageError(Exception):
    """The bytes are not a picture we can read. Retrying will not help."""


@dataclass
class DecodedImage:
    pixels: np.ndarray  # height x width x 3, RGB, uint8: shrunk for the model
    width: int  # size of the original photo (after rotating it upright)
    height: int
    scale: float  # pixels.width / width; divide model coordinates by it


def make_thumbnail(image: DecodedImage, size: int = 480, quality: int = 80) -> bytes:
    """A small JPEG preview for photo grids (a few dozen KB instead of megabytes)."""
    preview = Image.fromarray(image.pixels)
    preview.thumbnail((size, size))
    buffer = io.BytesIO()
    preview.save(buffer, "JPEG", quality=quality, optimize=True)
    return buffer.getvalue()


EXIF_ORIENTATION = 0x0112


def decode_image(data: bytes, max_side: int) -> DecodedImage:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            source = Image.open(io.BytesIO(data))  # reads only the header so far
            width, height = source.size
            if source.getexif().get(EXIF_ORIENTATION, 1) in (5, 6, 7, 8):
                width, height = height, width  # the photo is stored sideways
            # JPEGs can be decoded at 1/2, 1/4 or 1/8 size directly, which is far
            # faster than decoding everything and shrinking afterwards.
            source.draft("RGB", (max_side, max_side))
            # Phones store photos sideways plus an "orientation" tag. Without this
            # step, faces in portrait photos lie on their side and aren't detected.
            image = ImageOps.exif_transpose(source).convert("RGB")
    except (
        OSError,
        ValueError,
        Image.DecompressionBombWarning,
        Image.DecompressionBombError,
    ) as exc:
        raise InvalidImageError(f"Could not read the image: {exc}") from exc

    image.thumbnail((max_side, max_side))  # shrinks in place, keeps proportions
    return DecodedImage(
        pixels=np.asarray(image),
        width=width,
        height=height,
        scale=image.width / width,
    )
