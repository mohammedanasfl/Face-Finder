"""Tests for admin login, tokens and refresh-token rotation."""

import uuid

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.models import User
from app.auth.security import create_access_token, create_guest_token
from tests.conftest import ADMIN_PASSWORD, login


async def test_login_returns_access_and_refresh_tokens(client: AsyncClient, admin: User) -> None:
    tokens = await login(client, admin.email)
    assert tokens["token_type"] == "bearer"
    assert tokens["expires_in"] == 15 * 60

    me = await client.get(
        "/api/v1/users/me", headers={"Authorization": f"Bearer {tokens['access_token']}"}
    )
    assert me.status_code == 200
    assert me.json()["email"] == admin.email


async def test_login_ignores_email_case(client: AsyncClient, admin: User) -> None:
    await login(client, admin.email.upper())


async def test_wrong_password_and_unknown_email_get_the_same_answer(
    client: AsyncClient, admin: User
) -> None:
    wrong_password = await client.post(
        "/api/v1/auth/token", data={"username": admin.email, "password": "wrong password!"}
    )
    unknown_email = await client.post(
        "/api/v1/auth/token", data={"username": "nobody@example.com", "password": ADMIN_PASSWORD}
    )
    assert wrong_password.status_code == unknown_email.status_code == 401
    assert wrong_password.json()["detail"] == unknown_email.json()["detail"]
    assert wrong_password.headers["content-type"] == "application/problem+json"


async def test_deactivated_admin_cannot_log_in_or_use_old_tokens(
    client: AsyncClient, admin: User, session: AsyncSession
) -> None:
    tokens = await login(client, admin.email)
    admin.is_active = False
    await session.flush()

    me = await client.get(
        "/api/v1/users/me", headers={"Authorization": f"Bearer {tokens['access_token']}"}
    )
    assert me.status_code == 401
    retry = await client.post(
        "/api/v1/auth/token", data={"username": admin.email, "password": ADMIN_PASSWORD}
    )
    assert retry.status_code == 401


async def test_protected_routes_need_a_valid_token(client: AsyncClient, admin: User) -> None:
    assert (await client.get("/api/v1/users/me")).status_code == 401

    garbage = {"Authorization": "Bearer not-a-jwt"}
    assert (await client.get("/api/v1/users/me", headers=garbage)).status_code == 401

    expired = {"Authorization": f"Bearer {create_access_token(admin.id, ttl_s=-1)}"}
    assert (await client.get("/api/v1/users/me", headers=expired)).status_code == 401


async def test_guest_token_cannot_be_used_as_admin_token(client: AsyncClient, admin: User) -> None:
    guest = create_guest_token(uuid.uuid4(), uuid.uuid4(), ttl_s=600)
    response = await client.get("/api/v1/users/me", headers={"Authorization": f"Bearer {guest}"})
    assert response.status_code == 401


async def test_refresh_gives_a_new_pair_and_the_old_token_stops_working(
    client: AsyncClient, admin: User
) -> None:
    first = await login(client, admin.email)

    refreshed = await client.post(
        "/api/v1/auth/refresh", json={"refresh_token": first["refresh_token"]}
    )
    assert refreshed.status_code == 200
    second = refreshed.json()
    assert second["refresh_token"] != first["refresh_token"]

    me = await client.get(
        "/api/v1/users/me", headers={"Authorization": f"Bearer {second['access_token']}"}
    )
    assert me.status_code == 200


async def test_reusing_a_refresh_token_ends_the_whole_login(
    client: AsyncClient, admin: User
) -> None:
    first = await login(client, admin.email)
    second = (
        await client.post("/api/v1/auth/refresh", json={"refresh_token": first["refresh_token"]})
    ).json()

    # Someone replays the first (already used) token: assume it was stolen.
    replay = await client.post(
        "/api/v1/auth/refresh", json={"refresh_token": first["refresh_token"]}
    )
    assert replay.status_code == 401

    # ...so the newest token from the same login is cancelled as well.
    after = await client.post(
        "/api/v1/auth/refresh", json={"refresh_token": second["refresh_token"]}
    )
    assert after.status_code == 401


async def test_logout_cancels_the_refresh_token(client: AsyncClient, admin: User) -> None:
    tokens = await login(client, admin.email)
    logout = await client.post(
        "/api/v1/auth/logout", json={"refresh_token": tokens["refresh_token"]}
    )
    assert logout.status_code == 204

    refresh = await client.post(
        "/api/v1/auth/refresh", json={"refresh_token": tokens["refresh_token"]}
    )
    assert refresh.status_code == 401


async def test_logins_are_rate_limited_per_ip(client: AsyncClient, admin: User) -> None:
    for _ in range(10):
        await client.post("/api/v1/auth/token", data={"username": admin.email, "password": "nope"})

    blocked = await client.post(
        "/api/v1/auth/token", data={"username": admin.email, "password": ADMIN_PASSWORD}
    )
    assert blocked.status_code == 429
    assert int(blocked.headers["Retry-After"]) > 0
