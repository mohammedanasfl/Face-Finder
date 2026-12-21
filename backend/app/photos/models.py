"""Tables for photos and the faces found in them.

A photo row is two things at once:
  * the record of an uploaded photo, and
  * the worker's job: its `status` says what still has to happen to it.

    awaiting_upload -> queued -> processing -> indexed
                                     |
                                     +--> failed (after too many attempts)

A worker claims `queued` photos with SELECT ... FOR UPDATE SKIP LOCKED, so two
workers never get the same photo. It sets `lease_until`; if the worker crashes,
the lease runs out and another worker picks the photo up again. After a failed
attempt the photo goes back to `queued` with `retry_after` set a little later.
"""

import enum
import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.common.models import status_column
from app.database import UUID_V7, Base, Timestamps


class PhotoStatus(enum.StrEnum):
    AWAITING_UPLOAD = "awaiting_upload"  # row created, browser still uploading
    QUEUED = "queued"  # file is in storage, waiting for a worker
    PROCESSING = "processing"  # a worker holds the lease
    INDEXED = "indexed"  # faces saved in Postgres and Qdrant: searchable
    FAILED = "failed"  # gave up after too many attempts; see last_error


class Photo(Timestamps, Base):
    __tablename__ = "photos"
    __table_args__ = (
        # The same file can't be added to one event twice. (NULL hashes, for Drive
        # files not downloaded yet, never clash: Postgres treats NULLs as distinct.)
        UniqueConstraint("event_id", "sha256"),
        CheckConstraint("attempts >= 0", name="attempts_not_negative"),
        CheckConstraint("size_bytes IS NULL OR size_bytes > 0", name="size_positive"),
        # Partial indexes: they cover only the rows the worker searches for, so they
        # stay tiny however many indexed photos pile up.
        Index(
            "ix_photos_queued",
            "created_at",
            postgresql_where=text("status = 'queued'"),
        ),
        Index(
            "ix_photos_processing_lease",
            "lease_until",
            postgresql_where=text("status = 'processing'"),
        ),
        Index("ix_photos_event_status", "event_id", "status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, server_default=UUID_V7)
    event_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("events.id", ondelete="CASCADE"))
    import_job_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("import_jobs.id", ondelete="SET NULL"), index=True
    )
    storage_key: Mapped[str] = mapped_column(String(500), unique=True)  # path in the bucket
    original_filename: Mapped[str] = mapped_column(String(255))
    content_type: Mapped[str] = mapped_column(String(100))
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    sha256: Mapped[bytes | None] = mapped_column(LargeBinary(32))
    status: Mapped[PhotoStatus] = status_column(
        PhotoStatus, server_default=PhotoStatus.AWAITING_UPLOAD
    )
    attempts: Mapped[int] = mapped_column(Integer, server_default="0")
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # After a failed attempt, wait until this time before trying again ("backoff"),
    # so a short outage doesn't use up every attempt within seconds.
    retry_after: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(Text)
    width: Mapped[int | None] = mapped_column(Integer)
    height: Mapped[int | None] = mapped_column(Integer)
    face_count: Mapped[int | None] = mapped_column(Integer)


class Face(Base):
    """One face found in a photo.

    `id` is also the face's point ID in Qdrant. The worker derives it from the photo
    ID and the face's position in the photo, so re-processing a photo overwrites the
    same Qdrant points instead of adding duplicates.
    """

    __tablename__ = "faces"
    __table_args__ = (
        CheckConstraint("x2 > x1 AND y2 > y1", name="bbox_valid"),
        CheckConstraint("det_score BETWEEN 0 AND 1", name="det_score_range"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    photo_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("photos.id", ondelete="CASCADE"), index=True
    )
    # Copied from the photo so "all faces of an event" needs no join (stats, cleanup).
    event_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("events.id", ondelete="CASCADE"), index=True
    )
    # Bounding box in pixels of the original photo.
    x1: Mapped[int] = mapped_column(Integer)
    y1: Mapped[int] = mapped_column(Integer)
    x2: Mapped[int] = mapped_column(Integer)
    y2: Mapped[int] = mapped_column(Integer)
    det_score: Mapped[float] = mapped_column(Float)  # detector confidence, 0..1
    # 512 numbers stored as 16-bit floats (1 KB). A backup copy of what is in
    # Qdrant, so the vector index can be rebuilt without re-running the model.
    embedding: Mapped[bytes] = mapped_column(LargeBinary)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
