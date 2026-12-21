"""Admin login endpoints. Attendees never use these."""

from typing import Annotated

from fastapi import APIRouter, Depends, Response
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import service
from app.auth.dependencies import current_admin
from app.auth.models import User
from app.auth.schemas import RefreshRequest, TokenResponse, UserOut
from app.common.rate_limit import RateLimit
from app.config import get_settings
from app.database import get_session

router = APIRouter(tags=["auth"])
login_limit = RateLimit("login", per_minute=get_settings().login_rate_limit)

Session = Annotated[AsyncSession, Depends(get_session)]


@router.post("/auth/token", response_model=TokenResponse, dependencies=[Depends(login_limit)])
async def login(
    form: Annotated[OAuth2PasswordRequestForm, Depends()], session: Session
) -> TokenResponse:
    """OAuth2 password login. Send `username` (the email) and `password` as form fields."""
    user = await service.authenticate(session, form.username, form.password)
    return await service.issue_tokens(session, user.id)


@router.post("/auth/refresh", response_model=TokenResponse)
async def refresh(body: RefreshRequest, session: Session) -> TokenResponse:
    """Swap a refresh token for a new access + refresh token. Each works once."""
    return await service.rotate_refresh_token(session, body.refresh_token)


@router.post("/auth/logout", status_code=204)
async def logout(body: RefreshRequest, session: Session) -> Response:
    await service.logout(session, body.refresh_token)
    return Response(status_code=204)


@router.get("/users/me", response_model=UserOut)
async def me(admin: Annotated[User, Depends(current_admin)]) -> User:
    return admin
