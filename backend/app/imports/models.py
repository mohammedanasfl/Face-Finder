"""Table for Google Drive folder imports.

An import job works like a photo job: workers claim queued imports with
SELECT ... FOR UPDATE SKIP LOCKED and hold a lease while they work. The worker
lists the Drive folder, creates one photo row per image file, and copies the files
into our storage. Those photos then go through the normal photo pipeline.
"""

import enum
import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Integer, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from app.common.models import status_column
from app.database import UUID_V7, Base, Timestamps


class ImportStatus(enum.StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


class ImportJob(Timestamps, Base):
    __tablename__ = "import_jobs"
    __table_args__ = (
        CheckConstraint("attempts >= 0", name="attempts_not_negative"),
        CheckConstraint("imported_files >= 0", name="imported_not_negative"),
        Index("ix_import_jobs_queued", "created_at", postgresql_where=text("status = 'queued'")),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, server_default=UUID_V7)
    event_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("events.id", ondelete="CASCADE"), index=True
    )
    created_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    drive_folder_id: Mapped[str] = mapped_column(String(200))
    status: Mapped[ImportStatus] = status_column(ImportStatus, server_default=ImportStatus.QUEUED)
    total_files: Mapped[int | None] = mapped_column(Integer)  # known after listing the folder
    imported_files: Mapped[int] = mapped_column(Integer, server_default="0")
    attempts: Mapped[int] = mapped_column(Integer, server_default="0")
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    retry_after: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(Text)
