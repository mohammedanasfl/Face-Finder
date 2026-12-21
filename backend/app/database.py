"""PostgreSQL connection, sessions and the base class for all tables.

How a request uses the database:
    1. FastAPI calls `get_session()` and gives the route a fresh session.
    2. The route (through its service functions) reads and writes rows.
    3. If the route finishes normally, everything is committed together.
       If it raises an error, everything is rolled back: no half-saved data.
"""

from collections.abc import AsyncIterator
from datetime import datetime
from typing import Literal

from sqlalchemy import DateTime, MetaData, func, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.config import get_settings

settings = get_settings()

engine = create_async_engine(
    settings.database_url,
    echo=settings.db_echo,
    pool_size=settings.db_pool_size,
    max_overflow=settings.db_max_overflow,
    pool_timeout=settings.db_pool_timeout_s,
    # Before reusing a pooled connection, check it is still alive. Without this a
    # connection closed by Postgres (restart, idle timeout) would fail a request.
    pool_pre_ping=True,
    # Replace connections after 30 minutes so firewalls and proxies never cut
    # them off mid-use.
    pool_recycle=1800,
    connect_args={
        "server_settings": {
            "application_name": "facefind",
            "statement_timeout": str(settings.db_statement_timeout_ms),
            # End sessions stuck inside an open transaction for over a minute.
            "idle_in_transaction_session_timeout": "60000",
        }
    },
)

# expire_on_commit=False keeps loaded objects readable after commit. With async
# SQLAlchemy, re-loading an expired attribute would need an await we can't do
# while building the response.
SessionFactory = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)


async def get_session() -> AsyncIterator[AsyncSession]:
    """FastAPI dependency: one session (one transaction) per request."""
    async with SessionFactory() as session:
        try:
            yield session
            await session.commit()
        except BaseException:
            await session.rollback()
            raise


IsolationLevel = Literal["READ COMMITTED", "REPEATABLE READ", "SERIALIZABLE"]


async def set_isolation_level(
    session: AsyncSession, level: IsolationLevel, *, read_only: bool = False
) -> None:
    """Change the isolation level of the session's current transaction.

    Postgres defaults to READ COMMITTED: each statement sees data committed
    before *that statement* started. REPEATABLE READ makes every statement in the
    transaction see the same snapshot, which reports need so their numbers add
    up. Call this before the first query of the transaction.
    """
    mode = " READ ONLY" if read_only else ""
    await session.execute(text(f"SET TRANSACTION ISOLATION LEVEL {level}{mode}"))


# Fixed names for constraints and indexes, so migrations are predictable.
NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    """Every table class inherits from this."""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)


# uuidv7() is built into PostgreSQL 18. Unlike random UUIDs, v7 UUIDs start with
# a timestamp, so new rows land at the end of the primary-key index instead of
# at random places in it, which keeps inserts fast as tables grow.
UUID_V7 = text("uuidv7()")


class Timestamps:
    """Adds created_at and updated_at columns, filled in by Postgres."""

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
