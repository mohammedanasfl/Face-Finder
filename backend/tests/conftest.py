"""Shared test setup.

The tests talk to the real Postgres and S3 started by `make up`, but to a separate
database (facefind_test) and bucket, so your development data is never touched.

Each test runs inside a transaction that is rolled back at the end. Tests can't see
each other's rows, and the database is empty again after every test, without
having to delete anything.

Worker tests are the exception: workers open their own connections and really
commit, so those tests use the `committed_db` fixture, which empties the tables
before and after instead.
"""

import asyncio
import hashlib
import os
import secrets
import uuid
from argparse import Namespace
from collections.abc import AsyncIterator, Iterator

# Settings are read from the environment when the app is first imported,
# so these must be set before any `import app...` line below.
TEST_DATABASE_URL = "postgresql+asyncpg://facefind:facefind@localhost:5432/facefind_test"
os.environ.update(
    ENVIRONMENT="test",
    DATABASE_URL=TEST_DATABASE_URL,
    S3_BUCKET="facefind-test",
    REDIS_URL="redis://localhost:6379/15",  # Redis database 15: kept apart from dev data
    QDRANT_COLLECTION="faces_test",
    FACE_ENGINE="fake",
    GOOGLE_API_KEY="test-google-api-key",
    JWT_SECRET_KEY="test-secret-key-that-is-at-least-32-characters-long",
)

import pytest  # noqa: E402
from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from httpx import ASGITransport, AsyncClient  # noqa: E402
from qdrant_client import AsyncQdrantClient  # noqa: E402
from redis.asyncio import Redis  # noqa: E402
from sqlalchemy import text  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: E402

from app.auth.models import User  # noqa: E402
from app.auth.service import create_admin  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.database import engine, get_session  # noqa: E402
from app.events.models import Event  # noqa: E402
from app.faces.fake_engine import FakeFaceEngine  # noqa: E402
from app.faces.runner import FaceRunner  # noqa: E402
from app.faces.vector_store import ensure_collection, make_client  # noqa: E402
from app.main import create_app  # noqa: E402
from app.photos import storage  # noqa: E402
from app.photos.models import Photo  # noqa: E402

ADMIN_PASSWORD = "correct horse battery staple"


def alembic_config() -> Config:
    config = Config("alembic.ini")
    config.cmd_opts = Namespace(x=[f"db_url={TEST_DATABASE_URL}"])  # type: ignore[assignment]
    return config


@pytest.fixture(scope="session", autouse=True)
async def migrated_database() -> AsyncIterator[None]:
    """Rebuild the test database from the migrations once per test run.

    Going down to nothing and back up to the latest version also proves that every
    migration's downgrade works. Alembic runs its own event loop, so it runs in a
    worker thread.
    """
    config = alembic_config()
    await asyncio.to_thread(command.downgrade, config, "base")
    await asyncio.to_thread(command.upgrade, config, "head")
    yield
    await engine.dispose()


@pytest.fixture
async def session() -> AsyncIterator[AsyncSession]:
    """A session whose changes are all rolled back when the test ends.

    `create_savepoint` means a commit inside the code under test only releases a
    savepoint; the outer transaction we opened here still gets rolled back.
    """
    async with engine.connect() as connection:
        transaction = await connection.begin()
        db = AsyncSession(
            bind=connection, join_transaction_mode="create_savepoint", expire_on_commit=False
        )
        try:
            yield db
        finally:
            await db.close()
            await transaction.rollback()


@pytest.fixture
async def redis() -> AsyncIterator[Redis]:
    client = Redis.from_url(os.environ["REDIS_URL"], decode_responses=True)
    await client.flushdb()  # start every test with no rate-limit counters or cache
    yield client
    await client.aclose()


@pytest.fixture(scope="session")
def bucket() -> None:
    storage.ensure_bucket()


@pytest.fixture(scope="session")
async def qdrant() -> AsyncIterator[AsyncQdrantClient]:
    """A fresh, empty test collection for every test run."""
    settings = get_settings()
    client = make_client(settings)
    if await client.collection_exists(settings.qdrant_collection):
        await client.delete_collection(settings.qdrant_collection)
    await ensure_collection(client, settings.qdrant_collection)
    yield client
    await client.close()


@pytest.fixture(scope="session")
def face_runner() -> Iterator[FaceRunner]:
    runner = FaceRunner(FakeFaceEngine(), max_side=2048, parallel=2, max_waiting=8)
    yield runner
    runner.close()


ALL_TABLES = (
    "users, refresh_tokens, events, guest_sessions, photos, faces, import_jobs, idempotency_keys"
)


@pytest.fixture
async def committed_db() -> AsyncIterator[None]:
    """For tests whose code commits for real: empty every table before and after."""
    async with engine.begin() as connection:
        await connection.execute(text(f"TRUNCATE {ALL_TABLES} CASCADE"))
    yield
    async with engine.begin() as connection:
        await connection.execute(text(f"TRUNCATE {ALL_TABLES} CASCADE"))


@pytest.fixture
async def client(
    session: AsyncSession, redis: Redis, qdrant: AsyncQdrantClient, face_runner: FaceRunner
) -> AsyncIterator[AsyncClient]:
    """An HTTP client that calls the app in memory (no server needed).

    The app uses the test's rolled-back session instead of opening its own, so
    everything a request writes disappears after the test too.
    """
    app = create_app()

    async def use_test_session() -> AsyncIterator[AsyncSession]:
        yield session

    app.dependency_overrides[get_session] = use_test_session
    # The lifespan (startup code) doesn't run under ASGITransport, so set its pieces here.
    app.state.redis = redis
    app.state.qdrant = qdrant
    app.state.faces = face_runner
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
        yield http


async def login(client: AsyncClient, email: str, password: str = ADMIN_PASSWORD) -> dict[str, str]:
    response = await client.post(
        "/api/v1/auth/token", data={"username": email, "password": password}
    )
    assert response.status_code == 200, response.text
    tokens: dict[str, str] = response.json()
    return tokens


@pytest.fixture
async def admin(session: AsyncSession) -> User:
    return await create_admin(
        session, f"admin-{uuid.uuid4().hex[:8]}@example.com", ADMIN_PASSWORD, "Test Admin"
    )


@pytest.fixture
async def auth(client: AsyncClient, admin: User) -> dict[str, str]:
    """Headers that authenticate as `admin`."""
    tokens = await login(client, admin.email)
    return {"Authorization": f"Bearer {tokens['access_token']}"}


# --- Small helpers that create valid rows, so tests only spell out what matters ---


async def make_user(session: AsyncSession, email: str | None = None) -> User:
    user = User(
        email=email or f"admin-{uuid.uuid4().hex[:8]}@example.com",
        password_hash="not-a-real-hash",
        full_name="Test Admin",
    )
    session.add(user)
    await session.flush()  # sends the INSERT so Postgres fills in id and timestamps
    return user


async def make_event(session: AsyncSession, owner: User) -> Event:
    event = Event(owner_id=owner.id, name="Test event", share_code=secrets.token_urlsafe(12))
    session.add(event)
    await session.flush()
    return event


async def make_photo(
    session: AsyncSession, event: Event, content: bytes | None = b"photo-bytes"
) -> Photo:
    photo = Photo(
        event_id=event.id,
        storage_key=f"events/{event.id}/{uuid.uuid4()}.jpg",
        original_filename="IMG_0001.jpg",
        content_type="image/jpeg",
        sha256=hashlib.sha256(content).digest() if content is not None else None,
    )
    session.add(photo)
    await session.flush()
    return photo
