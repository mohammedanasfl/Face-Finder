"""Imports every table class, so SQLAlchemy and Alembic know about all of them.

When you add a new models.py file, import it here.
"""

from app.auth.models import RefreshToken, User
from app.common.models import IdempotencyKey
from app.database import Base
from app.events.models import Event, EventStatus, GuestSession
from app.imports.models import ImportJob, ImportStatus
from app.photos.models import Face, Photo, PhotoStatus

__all__ = [
    "Base",
    "Event",
    "EventStatus",
    "Face",
    "GuestSession",
    "IdempotencyKey",
    "ImportJob",
    "ImportStatus",
    "Photo",
    "PhotoStatus",
    "RefreshToken",
    "User",
]
