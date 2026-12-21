"""FastAPI dependencies that identify who is calling.

    @router.get("/events")
    async def list_events(admin: User = Depends(current_admin)): ...

`current_admin` rejects the request with 401 unless it carries a valid admin
access token; `current_guest` does the same for an attendee's guest token.
"""

import uuid
from dataclasses import dataclass

import jwt
from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer, OAuth2PasswordBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.models import User
from app.auth.security import decode_token
from app.common.errors import unauthorized
from app.database import get_session

# tokenUrl powers the "Authorize" button in the API docs at /docs.
admin_bearer = OAuth2PasswordBearer(tokenUrl="/api/v1/auth/token", auto_error=False)
guest_bearer = HTTPBearer(auto_error=False, description="Guest token from an event link")


async def current_admin(
    token: str | None = Depends(admin_bearer),
    session: AsyncSession = Depends(get_session),
) -> User:
    if token is None:
        raise unauthorized()
    try:
        claims = decode_token(token, "access")
    except jwt.PyJWTError as exc:
        raise unauthorized("Invalid or expired token") from exc

    # Look the user up on every request, so a deactivated admin is locked out
    # immediately instead of when their token expires.
    user = await session.get(User, uuid.UUID(claims["sub"]))
    if user is None or not user.is_active:
        raise unauthorized("Invalid or expired token")
    return user


@dataclass
class Guest:
    session_id: uuid.UUID
    event_id: uuid.UUID


async def current_guest(
    credentials: HTTPAuthorizationCredentials | None = Depends(guest_bearer),
) -> Guest:
    if credentials is None:
        raise unauthorized()
    try:
        claims = decode_token(credentials.credentials, "guest")
    except jwt.PyJWTError as exc:
        raise unauthorized("Invalid or expired guest token; open the event link again") from exc
    return Guest(session_id=uuid.UUID(claims["sub"]), event_id=uuid.UUID(claims["event"]))
