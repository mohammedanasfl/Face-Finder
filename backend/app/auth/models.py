"""Tables for admin accounts and their refresh tokens.

Only admins (event organizers) have accounts. Attendees never log in.
"""

import uuid
from datetime import datetime

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, LargeBinary, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.database import UUID_V7, Base, Timestamps


class User(Timestamps, Base):
    __tablename__ = "users"
    __table_args__ = (
        # Emails are saved in lower case, so "Anas@x.com" and "anas@x.com" can't
        # both exist. The service lower-cases input; this makes the rule absolute.
        CheckConstraint("email = lower(email)", name="email_lowercase"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, server_default=UUID_V7)
    email: Mapped[str] = mapped_column(String(320), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))  # Argon2id, never the password
    full_name: Mapped[str] = mapped_column(String(200))
    is_active: Mapped[bool] = mapped_column(Boolean, server_default="true")


class RefreshToken(Base):
    """One row per refresh token handed out.

    Rotation: every refresh swaps the old token for a new one and marks the old one
    `used_at`. All tokens from one login share a `family_id`. If a token that was
    already used shows up again, someone copied it, so the whole family is revoked.
    """

    __tablename__ = "refresh_tokens"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, server_default=UUID_V7)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    family_id: Mapped[uuid.UUID] = mapped_column(index=True)
    # SHA-256 of the token. The token itself is never stored, so a database leak
    # does not hand out working tokens.
    token_hash: Mapped[bytes] = mapped_column(LargeBinary(32), unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
