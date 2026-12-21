"""What the photo endpoints accept and return."""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from app.config import get_settings
from app.photos.models import PhotoStatus

# The image types we accept, and the file extension we store each one with.
FILE_EXTENSIONS = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/heic": ".heic",  # iPhone photos
}
ContentType = Literal["image/jpeg", "image/png", "image/webp", "image/heic"]


class FileToUpload(BaseModel):
    filename: str = Field(min_length=1, max_length=255)
    content_type: ContentType
    size_bytes: int = Field(gt=0)
    # The browser computes this (Web Crypto API) before uploading, so we can skip
    # files the event already has without transferring them.
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @field_validator("size_bytes")
    @classmethod
    def not_too_large(cls, size: int) -> int:
        limit = get_settings().max_upload_bytes
        if size > limit:
            raise ValueError(f"file is larger than {limit // (1024 * 1024)} MB")
        return size


class UploadRequest(BaseModel):
    files: list[FileToUpload] = Field(min_length=1, max_length=200)


class UploadTarget(BaseModel):
    photo_id: uuid.UUID
    filename: str
    sha256: str  # tells the browser which of its files this is, even if names repeat
    upload_url: str  # PUT the file here...
    headers: dict[str, str]  # ...with exactly these headers


class UploadResponse(BaseModel):
    uploads: list[UploadTarget]
    duplicates: list[str]  # filenames the event already has: nothing to upload


class CompleteRequest(BaseModel):
    photo_ids: list[uuid.UUID] = Field(min_length=1, max_length=200)


class CompleteResponse(BaseModel):
    queued: list[uuid.UUID]  # file found in storage: waiting for a worker now
    missing: list[uuid.UUID]  # no file in storage yet: upload it, then call again
    ignored: list[uuid.UUID]  # unknown ids, or photos already past this step


class PhotoOut(BaseModel):
    id: uuid.UUID
    original_filename: str
    status: PhotoStatus
    size_bytes: int | None
    face_count: int | None
    last_error: str | None
    created_at: datetime
    view_url: str | None  # temporary link to the image; null until it is uploaded
    thumbnail_url: str | None  # small preview; null until the worker has processed it


class PhotoPage(BaseModel):
    items: list[PhotoOut]
    next_cursor: uuid.UUID | None
