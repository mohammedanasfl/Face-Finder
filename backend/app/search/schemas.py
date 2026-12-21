"""What the selfie search returns."""

import uuid

from pydantic import BaseModel


class PhotoMatch(BaseModel):
    photo_id: uuid.UUID
    similarity: float  # 0..1: how closely the best face in the photo matches the selfie
    view_url: str  # temporary link to the full photo (valid ~15 minutes)
    thumbnail_url: str  # small preview for the results grid
    download_url: str  # same photo, but the browser saves it instead of showing it
    width: int | None
    height: int | None


class SearchResponse(BaseModel):
    matches: list[PhotoMatch]  # best match first
    cached: bool  # True if the answer came from the cache (same selfie searched recently)
