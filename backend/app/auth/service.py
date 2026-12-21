"""Login logic: checking passwords, handing out tokens, refresh-token rotation."""

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import security
from app.auth.models import RefreshToken, User
from app.auth.schemas import TokenResponse
from app.common.errors import AppError, unauthorized
from app.config import get_settings


def normalize_email(email: str) -> str:
    return email.strip().lower()


async def create_admin(session: AsyncSession, email: str, password: str, full_name: str) -> User:
    """Create an admin account. Used by `make create-admin` and `make seed`."""
    email = normalize_email(email)
    if len(password) < 12:
        raise AppError(422, "Password must be at least 12 characters")
    if await session.scalar(select(User.id).where(User.email == email)):
        raise AppError(409, f"An account for {email} already exists")
    user = User(email=email, password_hash=security.hash_password(password), full_name=full_name)
    session.add(user)
    await session.flush()
    return user


async def authenticate(session: AsyncSession, email: str, password: str) -> User:
    user = await session.scalar(select(User).where(User.email == normalize_email(email)))
    password_ok = security.verify_password(password, user.password_hash if user else None)
    # One message for every failure, so attackers can't learn which emails exist.
    if user is None or not password_ok or not user.is_active:
        raise unauthorized("Incorrect email or password")
    if security.password_needs_rehash(user.password_hash):
        user.password_hash = security.hash_password(password)  # upgrade old hashes silently
    return user


async def issue_tokens(
    session: AsyncSession, user_id: uuid.UUID, family_id: uuid.UUID | None = None
) -> TokenResponse:
    """A new access token + refresh token. `family_id` links tokens from one login."""
    settings = get_settings()
    refresh_token, token_hash = security.new_refresh_token()
    session.add(
        RefreshToken(
            user_id=user_id,
            family_id=family_id or uuid.uuid4(),
            token_hash=token_hash,
            expires_at=datetime.now(UTC) + timedelta(seconds=settings.refresh_token_ttl_s),
        )
    )
    await session.flush()
    return TokenResponse(
        access_token=security.create_access_token(user_id),
        refresh_token=refresh_token,
        expires_in=settings.access_token_ttl_s,
    )


async def _revoke_family(session: AsyncSession, family_id: uuid.UUID) -> None:
    await session.execute(
        update(RefreshToken)
        .where(RefreshToken.family_id == family_id, RefreshToken.revoked_at.is_(None))
        .values(revoked_at=datetime.now(UTC))
    )


async def rotate_refresh_token(session: AsyncSession, refresh_token: str) -> TokenResponse:
    """Swap a refresh token for a new pair. Each refresh token works only once.

    FOR UPDATE locks the token's row until this transaction ends. If two requests
    send the same token at the same moment, the second waits, then sees `used_at`
    already set, and is treated as a reuse.
    """
    token_hash = security.hash_refresh_token(refresh_token)
    row = await session.scalar(
        select(RefreshToken).where(RefreshToken.token_hash == token_hash).with_for_update()
    )
    now = datetime.now(UTC)
    if row is None or row.revoked_at is not None or row.expires_at <= now:
        raise unauthorized("Refresh token is invalid or expired")

    user = await session.get(User, row.user_id)
    if row.used_at is not None or user is None or not user.is_active:
        # Reuse means the token was probably copied by someone else. End the whole
        # login: the attacker's copy and the real user's newer token both stop working.
        await _revoke_family(session, row.family_id)
        # Commit now, because raising an error below would roll the revocation back.
        await session.commit()
        raise unauthorized("This session has ended. Please log in again.")

    row.used_at = now
    return await issue_tokens(session, row.user_id, family_id=row.family_id)


async def logout(session: AsyncSession, refresh_token: str) -> None:
    """End the login this refresh token belongs to. Unknown tokens are ignored."""
    token_hash = security.hash_refresh_token(refresh_token)
    row = await session.scalar(select(RefreshToken).where(RefreshToken.token_hash == token_hash))
    if row is not None:
        await _revoke_family(session, row.family_id)
