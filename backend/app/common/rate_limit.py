"""Rate limiting with Redis: at most N requests per minute per client.

How it works (a "fixed window" counter):
  * Time is split into one-minute windows. Each client gets one counter per window,
    stored in Redis under a key like  ratelimit:login:203.0.113.7:29012345
  * Every request adds 1 to the counter (INCR is atomic, so two API servers
    counting at the same moment never lose a count).
  * The key expires by itself when the window ends, so old counters clean up.
  * Above the limit we answer 429 Too Many Requests with a Retry-After header.

If Redis is down we let the request through ("fail open"): being briefly
unprotected is better than the whole site refusing every login.

Usage on a route:
    login_limit = RateLimit("login", per_minute=10)

    @router.post("/token", dependencies=[Depends(login_limit)])
"""

import logging
import time

from fastapi import Depends, Request
from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.common.errors import AppError
from app.common.redis import get_redis
from app.config import get_settings

log = logging.getLogger(__name__)

WINDOW_S = 60


def client_ip(request: Request) -> str:
    """The visitor's IP address."""
    if get_settings().trust_cloudflare_ip_header:
        cloudflare_ip = request.headers.get("CF-Connecting-IP")
        if cloudflare_ip:
            return cloudflare_ip
    return request.client.host if request.client else "unknown"


class RateLimit:
    def __init__(self, name: str, per_minute: int) -> None:
        self.name = name
        self.per_minute = per_minute

    async def __call__(self, request: Request, redis: Redis = Depends(get_redis)) -> None:
        if not get_settings().rate_limit_enabled:
            return
        await self.hit(redis, client_ip(request))

    async def hit(self, redis: Redis, identity: str) -> None:
        """Count one request for `identity`; raise 429 if it is over the limit."""
        now = time.time()
        window = int(now // WINDOW_S)
        key = f"ratelimit:{self.name}:{identity}:{window}"
        try:
            # A pipeline sends both commands in one round trip; transaction=True
            # wraps them in MULTI/EXEC so they run together.
            async with redis.pipeline(transaction=True) as pipe:
                pipe.incr(key)
                pipe.expire(key, WINDOW_S, nx=True)  # set the expiry only once
                count, _ = await pipe.execute()
        except RedisError:
            log.warning("Redis unavailable; skipping rate limit %s", self.name)
            return

        if count > self.per_minute:
            retry_after = int(WINDOW_S - (now % WINDOW_S)) + 1
            raise AppError(
                429,
                "Too many requests. Please wait a moment and try again.",
                headers={"Retry-After": str(retry_after)},
            )
