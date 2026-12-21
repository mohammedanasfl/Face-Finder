"""Idempotency keys: retrying a POST never does the work twice.

The problem: the browser sends "create 200 uploads", the network drops before the
answer arrives, and the browser retries. Without protection we'd create everything
twice. So clients send a random `Idempotency-Key` header (a UUID) with such requests,
and reuse the same key when they retry.

How it works, inside the request's single database transaction:
  1. INSERT a row (user_id, key) ... ON CONFLICT DO NOTHING.
  2. If the insert succeeded, this is the first time we see the key: do the work,
     save the response in that row, and commit everything together.
  3. If the row already exists, return the saved response instead of redoing the work.

What if the retry arrives while the first request is still running? Postgres makes
the second INSERT *wait* for the first transaction, because both try to create the
same primary key. When the first commits, the second sees the finished row and
replays its response. If the first fails and rolls back, the second does the work.
So the work runs exactly once, and we never need a "still in progress" state.
"""

import hashlib
import json
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.errors import AppError
from app.common.models import IdempotencyKey
from app.config import get_settings


@dataclass
class IdempotentResult:
    status_code: int
    body: dict[str, Any]
    replayed: bool  # True when this is a saved answer from an earlier request

    @property
    def headers(self) -> dict[str, str]:
        return {"Idempotent-Replayed": "true"} if self.replayed else {}


def _request_fingerprint(path: str, body: Any) -> bytes:
    canonical = json.dumps({"path": path, "body": body}, sort_keys=True, default=str)
    return hashlib.sha256(canonical.encode()).digest()


async def run_idempotent(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    key: str,
    path: str,
    request_body: Any,
    status_code: int,
    work: Callable[[], Awaitable[dict[str, Any]]],
) -> IdempotentResult:
    """Run `work()` once per (user, key); replay its saved JSON answer on retries."""
    key = key.strip()
    if not 1 <= len(key) <= 255:
        raise AppError(422, "Idempotency-Key must be 1 to 255 characters long")

    fingerprint = _request_fingerprint(path, request_body)
    inserted = await session.scalar(
        insert(IdempotencyKey)
        .values(user_id=user_id, key=key, request_hash=fingerprint)
        .on_conflict_do_nothing()
        .returning(IdempotencyKey.key)
    )

    if inserted is None:
        saved = await session.get(IdempotencyKey, (user_id, key))
        if saved is None or saved.status_code is None or saved.response_body is None:
            raise AppError(409, "A request with this Idempotency-Key is still in progress")
        if saved.request_hash != fingerprint:
            # Same key, different request: a client bug. Replaying the old answer
            # would be wrong, and doing the new work would break the key's promise.
            raise AppError(422, "This Idempotency-Key was already used for a different request")
        return IdempotentResult(saved.status_code, saved.response_body, replayed=True)

    body = await work()
    saved = await session.get(IdempotencyKey, (user_id, key))
    assert saved is not None
    saved.status_code = status_code
    saved.response_body = body
    return IdempotentResult(status_code, body, replayed=False)


async def delete_expired_keys(session: AsyncSession) -> int:
    """Remove saved answers older than the TTL. The worker calls this periodically."""
    cutoff = datetime.now(UTC) - timedelta(seconds=get_settings().idempotency_key_ttl_s)
    result = await session.execute(delete(IdempotencyKey).where(IdempotencyKey.created_at < cutoff))
    return int(result.rowcount or 0)  # type: ignore[attr-defined]
