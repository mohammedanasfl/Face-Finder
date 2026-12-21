"""The shared Redis (Valkey) client.

It is created once when the app starts (see app/main.py) and stored on
`app.state.redis`. Routes get it through the `get_redis` dependency.

Redis only holds data we can afford to lose: rate-limit counters and cached
search results. If Redis restarts, nothing important is gone.
"""

from fastapi import Request
from redis.asyncio import Redis


def get_redis(request: Request) -> Redis:
    redis: Redis = request.app.state.redis
    return redis
