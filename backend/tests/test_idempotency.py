"""Idempotency under real concurrency: two identical requests at the same moment.

This needs two separate database connections that really commit, so it doesn't use
the rolled-back `session` fixture. It cleans up after itself instead.
"""

import asyncio
import contextlib
from collections.abc import Awaitable, Callable

from sqlalchemy import delete, text

from app.common.idempotency import IdempotentResult, run_idempotent
from app.common.models import IdempotencyKey
from app.database import SessionFactory
from tests.conftest import make_user


async def test_simultaneous_retries_do_the_work_exactly_once() -> None:
    async with SessionFactory() as setup:
        user = await make_user(setup)
        await setup.commit()

    work_runs = 0
    first_is_working = asyncio.Event()

    async def slow_work() -> dict[str, object]:
        nonlocal work_runs
        work_runs += 1
        first_is_working.set()
        await asyncio.sleep(0.3)  # the second request arrives while we're busy
        return {"created": "the thing"}

    async def request() -> IdempotentResult:
        async with SessionFactory() as session:
            result = await run_idempotent(
                session,
                user_id=user.id,
                key="same-key",
                path="/demo",
                request_body={"a": 1},
                status_code=201,
                work=slow_work,
            )
            await session.commit()
            return result

    try:
        first = asyncio.create_task(request())
        await first_is_working.wait()
        second = asyncio.create_task(request())  # blocks on Postgres until the first commits
        results = await asyncio.gather(first, second)

        assert work_runs == 1
        assert [r.replayed for r in results] == [False, True]
        assert results[0].body == results[1].body == {"created": "the thing"}
    finally:
        async with SessionFactory() as cleanup:
            await cleanup.execute(delete(IdempotencyKey).where(IdempotencyKey.user_id == user.id))
            await cleanup.execute(text("DELETE FROM users WHERE id = :id"), {"id": user.id})
            await cleanup.commit()


async def test_if_the_first_request_fails_a_retry_does_the_work() -> None:
    async with SessionFactory() as setup:
        user = await make_user(setup)
        await setup.commit()

    async def failing_work() -> dict[str, object]:
        raise RuntimeError("storage was down")

    async def working_work() -> dict[str, object]:
        return {"ok": True}

    async def request(work: Callable[[], Awaitable[dict[str, object]]]) -> IdempotentResult:
        async with SessionFactory() as session:
            try:
                result = await run_idempotent(
                    session,
                    user_id=user.id,
                    key="retry-key",
                    path="/demo",
                    request_body={},
                    status_code=201,
                    work=work,
                )
                await session.commit()
                return result
            except BaseException:
                await session.rollback()  # what get_session does when a route fails
                raise

    try:
        with contextlib.suppress(RuntimeError):  # the first attempt fails
            await request(failing_work)
        retry = await request(working_work)
        assert retry.replayed is False  # the failed attempt left nothing behind
        assert retry.body == {"ok": True}
    finally:
        async with SessionFactory() as cleanup:
            await cleanup.execute(delete(IdempotencyKey).where(IdempotencyKey.user_id == user.id))
            await cleanup.execute(text("DELETE FROM users WHERE id = :id"), {"id": user.id})
            await cleanup.commit()
