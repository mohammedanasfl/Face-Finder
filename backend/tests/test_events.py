"""Tests for events, share links, guest sessions, progress and stats."""

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.models import User
from app.auth.service import create_admin
from app.photos.models import PhotoStatus
from tests.conftest import ADMIN_PASSWORD, login, make_photo


async def create_event(client: AsyncClient, auth: dict[str, str], name: str = "Wedding") -> dict:
    response = await client.post("/api/v1/events", json={"name": name}, headers=auth)
    assert response.status_code == 201, response.text
    event: dict = response.json()
    return event


async def test_create_and_get_event(client: AsyncClient, auth: dict[str, str]) -> None:
    event = await create_event(client, auth)
    assert event["status"] == "draft"
    assert len(event["share_code"]) == 12

    fetched = await client.get(f"/api/v1/events/{event['id']}", headers=auth)
    assert fetched.json() == event


async def test_list_events_pages_newest_first(client: AsyncClient, auth: dict[str, str]) -> None:
    names = [f"Event {n}" for n in range(5)]
    for name in names:
        await create_event(client, auth, name)

    first = (await client.get("/api/v1/events?limit=2", headers=auth)).json()
    assert [e["name"] for e in first["items"]] == ["Event 4", "Event 3"]

    second = (
        await client.get(f"/api/v1/events?limit=2&cursor={first['next_cursor']}", headers=auth)
    ).json()
    assert [e["name"] for e in second["items"]] == ["Event 2", "Event 1"]

    last = (
        await client.get(f"/api/v1/events?limit=2&cursor={second['next_cursor']}", headers=auth)
    ).json()
    assert [e["name"] for e in last["items"]] == ["Event 0"]
    assert last["next_cursor"] is None


async def test_admins_cannot_see_each_others_events(
    client: AsyncClient, auth: dict[str, str], session: AsyncSession
) -> None:
    event = await create_event(client, auth)
    other = await create_admin(session, "other@example.com", ADMIN_PASSWORD, "Other Admin")
    other_auth = {"Authorization": f"Bearer {(await login(client, other.email))['access_token']}"}

    hidden = await client.get(f"/api/v1/events/{event['id']}", headers=other_auth)
    assert hidden.status_code == 404
    listed = (await client.get("/api/v1/events", headers=other_auth)).json()
    assert listed["items"] == []


async def test_update_only_changes_the_fields_sent(
    client: AsyncClient, auth: dict[str, str]
) -> None:
    event = await create_event(client, auth)
    updated = await client.patch(
        f"/api/v1/events/{event['id']}", json={"status": "published"}, headers=auth
    )
    assert updated.status_code == 200
    assert updated.json()["status"] == "published"
    assert updated.json()["name"] == "Wedding"

    archive_attempt = await client.patch(
        f"/api/v1/events/{event['id']}", json={"status": "archived"}, headers=auth
    )
    assert archive_attempt.status_code == 422  # archiving goes through DELETE


async def test_delete_archives_now_and_answers_202(
    client: AsyncClient, auth: dict[str, str]
) -> None:
    event = await create_event(client, auth)
    deleted = await client.delete(f"/api/v1/events/{event['id']}", headers=auth)
    assert deleted.status_code == 202
    assert deleted.json()["status"] == "archived"
    assert deleted.json()["delete_after"] is not None


async def test_attendee_flow_needs_a_published_event_and_consent(
    client: AsyncClient, auth: dict[str, str]
) -> None:
    event = await create_event(client, auth)
    link = f"/api/v1/public/events/{event['share_code']}"

    assert (await client.get(link)).status_code == 404  # still a draft

    await client.patch(f"/api/v1/events/{event['id']}", json={"status": "published"}, headers=auth)
    info = await client.get(link)
    assert info.json() == {"name": "Wedding", "searchable_photos": 0}

    no_consent = await client.post(f"{link}/session", json={"consent": False})
    assert no_consent.status_code == 422

    started = await client.post(f"{link}/session", json={"consent": True})
    assert started.status_code == 201
    assert started.json()["event_name"] == "Wedding"
    assert started.json()["guest_token"]


async def test_rotating_the_share_code_turns_the_old_link_off(
    client: AsyncClient, auth: dict[str, str]
) -> None:
    event = await create_event(client, auth)
    await client.patch(f"/api/v1/events/{event['id']}", json={"status": "published"}, headers=auth)

    rotated = (await client.post(f"/api/v1/events/{event['id']}/share-code", headers=auth)).json()
    assert rotated["share_code"] != event["share_code"]
    assert (await client.get(f"/api/v1/public/events/{event['share_code']}")).status_code == 404
    assert (await client.get(f"/api/v1/public/events/{rotated['share_code']}")).status_code == 200


async def test_opening_event_links_is_rate_limited(
    client: AsyncClient, auth: dict[str, str]
) -> None:
    event = await create_event(client, auth)
    await client.patch(f"/api/v1/events/{event['id']}", json={"status": "published"}, headers=auth)
    url = f"/api/v1/public/events/{event['share_code']}/session"

    statuses = [(await client.post(url, json={"consent": True})).status_code for _ in range(21)]
    assert statuses[:20] == [201] * 20
    assert statuses[20] == 429


async def test_progress_and_stats_count_photos_by_status(
    client: AsyncClient, auth: dict[str, str], session: AsyncSession, admin: User
) -> None:
    event_json = await create_event(client, auth)
    from app.events.models import Event

    event = await session.get(Event, event_json["id"])
    assert event is not None
    photos = [await make_photo(session, event, content=f"photo {n}".encode()) for n in range(4)]
    photos[0].status = PhotoStatus.INDEXED
    photos[0].face_count = 3
    photos[1].status = PhotoStatus.INDEXED
    photos[1].face_count = 1
    photos[2].status = PhotoStatus.FAILED
    await session.flush()

    progress = (await client.get(f"/api/v1/events/{event.id}/progress", headers=auth)).json()
    assert progress == {
        "awaiting_upload": 1,
        "queued": 0,
        "processing": 0,
        "indexed": 2,
        "failed": 1,
        "total": 4,
    }

    stats = (await client.get(f"/api/v1/events/{event.id}/stats", headers=auth)).json()
    assert (stats["photos"], stats["indexed"], stats["failed"], stats["faces"]) == (4, 2, 1, 4)
    assert stats["avg_faces_per_photo"] == 2.0
    assert stats["timeline"][-1]["running_total"] == 4
