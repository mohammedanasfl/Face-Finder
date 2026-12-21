"""Everything a worker needs, created once at startup and passed to each job."""

from dataclasses import dataclass
from datetime import timedelta

from qdrant_client import AsyncQdrantClient
from redis.asyncio import Redis

from app.config import Settings
from app.faces.runner import FaceRunner


@dataclass
class WorkerContext:
    settings: Settings
    faces: FaceRunner
    qdrant: AsyncQdrantClient
    redis: Redis

    @property
    def lease(self) -> timedelta:
        return timedelta(seconds=self.settings.photo_lease_s)

    def backoff(self, attempts: int) -> timedelta:
        """Wait 30 s after the 1st failure, 60 s after the 2nd, 120 s after the 3rd..."""
        return timedelta(seconds=30 * 2 ** max(0, attempts - 1))
