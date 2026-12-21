"""Tests for the database schema: constraints, cascades, indexes and isolation.

These check the rules Postgres itself enforces, so bad data is rejected even if
some application code forgets a check.
"""

import asyncio
import uuid

import pytest
from alembic import command
from sqlalchemy import delete, func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import SessionFactory, set_isolation_level
from app.events.models import Event
from app.photos.models import Face, Photo
from tests.conftest import alembic_config, make_event, make_photo, make_user


async def test_models_and_migrations_match() -> None:
    # Fails if someone changed a model but forgot to create a migration.
    await asyncio.to_thread(command.check, alembic_config())


async def test_new_rows_get_time_ordered_ids_and_timestamps(session: AsyncSession) -> None:
    user = await make_user(session)
    assert user.id.version == 7  # uuidv7(): starts with a timestamp
    assert user.created_at is not None

    second = await make_user(session)
    assert second.id > user.id  # later rows get larger ids


async def test_email_must_be_lowercase(session: AsyncSession) -> None:
    with pytest.raises(IntegrityError, match="ck_users_email_lowercase"):
        await make_user(session, email="Admin@Example.com")


async def test_email_must_be_unique(session: AsyncSession) -> None:
    await make_user(session, email="same@example.com")
    with pytest.raises(IntegrityError, match="uq_users_email"):
        await make_user(session, email="same@example.com")


async def test_same_photo_cannot_be_added_to_one_event_twice(session: AsyncSession) -> None:
    event = await make_event(session, await make_user(session))
    await make_photo(session, event, content=b"same file")
    with pytest.raises(IntegrityError, match="uq_photos_event_id_sha256"):
        await make_photo(session, event, content=b"same file")


async def test_same_photo_can_be_in_two_events(session: AsyncSession) -> None:
    owner = await make_user(session)
    await make_photo(session, await make_event(session, owner), content=b"same file")
    await make_photo(session, await make_event(session, owner), content=b"same file")


async def test_photos_without_a_hash_yet_never_clash(session: AsyncSession) -> None:
    # Drive files get their hash only after download; NULLs are not "equal" in SQL.
    event = await make_event(session, await make_user(session))
    await make_photo(session, event, content=None)
    await make_photo(session, event, content=None)


async def test_database_rejects_unknown_status(session: AsyncSession) -> None:
    event = await make_event(session, await make_user(session))
    photo = await make_photo(session, event)
    with pytest.raises(IntegrityError, match="ck_photos_photostatus"):
        await session.execute(
            text("UPDATE photos SET status = 'lost' WHERE id = :id"), {"id": photo.id}
        )


async def test_face_box_must_have_positive_size(session: AsyncSession) -> None:
    event = await make_event(session, await make_user(session))
    photo = await make_photo(session, event)
    session.add(
        Face(
            id=uuid.uuid4(),
            photo_id=photo.id,
            event_id=event.id,
            x1=100,
            y1=100,
            x2=50,  # right edge left of the left edge: impossible
            y2=150,
            det_score=0.9,
            embedding=b"\x00" * 1024,
        )
    )
    with pytest.raises(IntegrityError, match="ck_faces_bbox_valid"):
        await session.flush()


async def test_deleting_an_event_deletes_its_photos_and_faces(session: AsyncSession) -> None:
    event = await make_event(session, await make_user(session))
    photo = await make_photo(session, event)
    session.add(
        Face(
            id=uuid.uuid4(),
            photo_id=photo.id,
            event_id=event.id,
            x1=0,
            y1=0,
            x2=10,
            y2=10,
            det_score=0.9,
            embedding=b"\x00" * 1024,
        )
    )
    await session.flush()

    await session.execute(delete(Event).where(Event.id == event.id))

    photos_left = await session.scalar(select(func.count()).where(Photo.event_id == event.id))
    faces_left = await session.scalar(select(func.count()).where(Face.event_id == event.id))
    assert (photos_left, faces_left) == (0, 0)  # ON DELETE CASCADE did the work


async def test_admin_who_still_owns_events_cannot_be_deleted(session: AsyncSession) -> None:
    owner = await make_user(session)
    await make_event(session, owner)
    with pytest.raises(IntegrityError, match="fk_events_owner_id_users"):
        await session.execute(text("DELETE FROM users WHERE id = :id"), {"id": owner.id})


async def test_worker_queue_query_uses_the_small_partial_index(session: AsyncSession) -> None:
    # With only a few test rows Postgres would just scan the table; turning that off
    # shows the partial index *matches* the worker's query, so it will be used at scale.
    await session.execute(text("SET LOCAL enable_seqscan = off"))
    plan_lines = await session.scalars(
        text(
            "EXPLAIN SELECT id FROM photos WHERE status = 'queued' "
            "ORDER BY created_at LIMIT 10 FOR UPDATE SKIP LOCKED"
        )
    )
    assert "ix_photos_queued" in "\n".join(plan_lines)


async def test_repeatable_read_keeps_one_snapshot_for_the_whole_transaction() -> None:
    """Shows why reports use REPEATABLE READ (needs real commits, so no rollback fixture)."""
    async with SessionFactory() as setup:
        owner = await make_user(setup)
        await setup.commit()

    try:
        async with SessionFactory() as report, SessionFactory() as writer:
            await set_isolation_level(report, "REPEATABLE READ", read_only=True)
            count_query = select(func.count()).select_from(Event).where(Event.owner_id == owner.id)
            before = await report.scalar(count_query)

            await make_event(writer, owner)  # another request adds an event and commits
            await writer.commit()

            during = await report.scalar(count_query)
            assert before == during == 0  # the report still sees its original snapshot

        async with SessionFactory() as fresh:
            assert await fresh.scalar(count_query) == 1  # a new transaction sees the event
    finally:
        async with SessionFactory() as cleanup:
            await cleanup.execute(delete(Event).where(Event.owner_id == owner.id))
            await cleanup.execute(text("DELETE FROM users WHERE id = :id"), {"id": owner.id})
            await cleanup.commit()
