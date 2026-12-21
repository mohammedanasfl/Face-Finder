"""Health checks, used by Docker, the load balancer and uptime monitors.

/health/live   "the process is running"; never touches other services.
/health/ready  "this instance can serve traffic"; checks every service we need.
"""

import asyncio
import logging

import httpx
from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.redis import get_redis
from app.config import get_settings
from app.database import get_session
from app.photos import storage

log = logging.getLogger(__name__)
router = APIRouter(prefix="/health", tags=["health"])


@router.get("/live")
async def live() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/ready")
async def ready(
    session: AsyncSession = Depends(get_session), redis: Redis = Depends(get_redis)
) -> JSONResponse:
    settings = get_settings()

    async def postgres() -> None:
        await session.execute(text("SELECT 1"))

    async def redis_ping() -> None:
        await redis.ping()

    async def qdrant() -> None:
        async with httpx.AsyncClient(timeout=2) as client:
            (await client.get(f"{settings.qdrant_url}/readyz")).raise_for_status()

    async def photo_storage() -> None:
        await asyncio.to_thread(storage.ensure_bucket)

    checks = {"postgres": postgres, "redis": redis_ping, "qdrant": qdrant, "storage": photo_storage}
    results: dict[str, str] = {}
    for name, check in checks.items():
        try:
            await asyncio.wait_for(check(), timeout=3)
            results[name] = "ok"
        except Exception as exc:  # a health check must report failures, not crash
            log.warning("health check %s failed: %s", name, exc)
            results[name] = "unavailable"

    healthy = all(value == "ok" for value in results.values())
    return JSONResponse(
        {"status": "ok" if healthy else "degraded", "checks": results},
        status_code=200 if healthy else 503,
    )
