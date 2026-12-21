"""Shared table helpers and the idempotency-key table."""

import enum
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, Enum, ForeignKey, Integer, LargeBinary, String, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


def status_column(enum_class: type[enum.Enum], **kwargs: Any) -> Any:
    """A status column stored as text with a CHECK constraint listing the allowed values.

    We use text + CHECK instead of a native Postgres ENUM type because adding a new
    value later is then just a normal migration, with no ALTER TYPE.
    """
    return mapped_column(
        Enum(
            enum_class,
            native_enum=False,
            create_constraint=True,
            length=20,
            values_callable=lambda members: [member.value for member in members],
            validate_strings=True,
        ),
        **kwargs,
    )


class IdempotencyKey(Base):
    """Remembers the answer to a POST request sent with an `Idempotency-Key` header.

    If the browser retries the same request (say, after a network error), we return
    the saved answer instead of doing the work twice. `status_code` stays NULL while
    the first request is still running, so a retry arriving mid-way gets a 409.
    """

    __tablename__ = "idempotency_keys"

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    key: Mapped[str] = mapped_column(String(255), primary_key=True)
    # Hash of method + path + body: the same key reused for a *different* request
    # is a client bug, and we reject it instead of returning the wrong answer.
    request_hash: Mapped[bytes] = mapped_column(LargeBinary(32))
    status_code: Mapped[int | None] = mapped_column(Integer)
    response_body: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True
    )
