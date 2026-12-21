"""Tests for the two-step upload, idempotency keys and Drive imports."""

import hashlib
import uuid

import httpx
import pytest
from httpx import AsyncClient

pytestmark = pytest.mark.usefixtures("bucket")


def describe(content: bytes, filename: str = "IMG_0001.jpg") -> dict:
    return {
        "filename": filename,
        "content_type": "image/jpeg",
        "size_bytes": len(content),
        "sha256": hashlib.sha256(content).hexdigest(),
    }


async def new_event(client: AsyncClient, auth: dict[str, str]) -> str:
    response = await client.post("/api/v1/events", json={"name": "Conference"}, headers=auth)
    event_id: str = response.json()["id"]
    return event_id


def with_key(auth: dict[str, str], key: str | None = None) -> dict[str, str]:
    return {**auth, "Idempotency-Key": key or str(uuid.uuid4())}


async def test_full_upload_flow_queues_the_photo(client: AsyncClient, auth: dict[str, str]) -> None:
    event_id = await new_event(client, auth)
    content = b"\xff\xd8 a real photo would go here"

    step1 = await client.post(
        f"/api/v1/events/{event_id}/uploads",
        json={"files": [describe(content)]},
        headers=with_key(auth),
    )
    assert step1.status_code == 201, step1.text
    target = step1.json()["uploads"][0]

    async with httpx.AsyncClient() as browser:  # step 2: straight to storage
        put = await browser.put(target["upload_url"], content=content, headers=target["headers"])
        assert put.status_code == 200

    step3 = await client.post(
        f"/api/v1/events/{event_id}/uploads/complete",
        json={"photo_ids": [target["photo_id"]]},
        headers=auth,
    )
    assert step3.json() == {"queued": [target["photo_id"]], "missing": [], "ignored": []}

    photo = (await client.get(f"/api/v1/photos/{target['photo_id']}", headers=auth)).json()
    assert photo["status"] == "queued"
    assert photo["size_bytes"] == len(content)
    assert photo["view_url"]

    again = await client.post(
        f"/api/v1/events/{event_id}/uploads/complete",
        json={"photo_ids": [target["photo_id"]]},
        headers=auth,
    )
    assert again.json()["ignored"] == [target["photo_id"]]  # calling twice is harmless


async def test_completing_before_uploading_reports_missing(
    client: AsyncClient, auth: dict[str, str]
) -> None:
    event_id = await new_event(client, auth)
    step1 = await client.post(
        f"/api/v1/events/{event_id}/uploads",
        json={"files": [describe(b"never uploaded")]},
        headers=with_key(auth),
    )
    photo_id = step1.json()["uploads"][0]["photo_id"]

    step3 = await client.post(
        f"/api/v1/events/{event_id}/uploads/complete", json={"photo_ids": [photo_id]}, headers=auth
    )
    assert step3.json()["missing"] == [photo_id]


async def test_retry_with_the_same_key_replays_the_first_answer(
    client: AsyncClient, auth: dict[str, str]
) -> None:
    event_id = await new_event(client, auth)
    url = f"/api/v1/events/{event_id}/uploads"
    body = {"files": [describe(b"one"), describe(b"two", "IMG_0002.jpg")]}
    headers = with_key(auth)

    first = await client.post(url, json=body, headers=headers)
    retry = await client.post(url, json=body, headers=headers)

    assert retry.status_code == first.status_code == 201
    assert retry.json() == first.json()  # same photo ids: nothing created twice
    assert retry.headers["Idempotent-Replayed"] == "true"
    assert "Idempotent-Replayed" not in first.headers


async def test_same_key_for_a_different_request_is_rejected(
    client: AsyncClient, auth: dict[str, str]
) -> None:
    event_id = await new_event(client, auth)
    url = f"/api/v1/events/{event_id}/uploads"
    headers = with_key(auth)

    await client.post(url, json={"files": [describe(b"one")]}, headers=headers)
    different = await client.post(url, json={"files": [describe(b"other")]}, headers=headers)
    assert different.status_code == 422


async def test_upload_requires_an_idempotency_key(
    client: AsyncClient, auth: dict[str, str]
) -> None:
    event_id = await new_event(client, auth)
    response = await client.post(
        f"/api/v1/events/{event_id}/uploads", json={"files": [describe(b"x")]}, headers=auth
    )
    assert response.status_code == 422


async def test_files_the_event_already_has_are_skipped(
    client: AsyncClient, auth: dict[str, str]
) -> None:
    event_id = await new_event(client, auth)
    url = f"/api/v1/events/{event_id}/uploads"
    await client.post(url, json={"files": [describe(b"shared")]}, headers=with_key(auth))

    second = await client.post(
        url,
        json={
            "files": [
                describe(b"shared", "copy-of-shared.jpg"),
                describe(b"new", "new.jpg"),
                describe(b"new", "new-again.jpg"),  # the same file twice in one request
            ]
        },
        headers=with_key(auth),
    )
    body = second.json()
    assert [u["filename"] for u in body["uploads"]] == ["new.jpg"]
    assert body["duplicates"] == ["copy-of-shared.jpg", "new-again.jpg"]


async def test_upload_validation(client: AsyncClient, auth: dict[str, str]) -> None:
    event_id = await new_event(client, auth)
    url = f"/api/v1/events/{event_id}/uploads"

    not_an_image = {**describe(b"x"), "content_type": "text/html"}
    too_big = {**describe(b"x"), "size_bytes": 500 * 1024 * 1024}
    for bad in (not_an_image, too_big):
        response = await client.post(url, json={"files": [bad]}, headers=with_key(auth))
        assert response.status_code == 422
        assert response.json()["errors"]


async def test_archived_events_take_no_new_photos(
    client: AsyncClient, auth: dict[str, str]
) -> None:
    event_id = await new_event(client, auth)
    await client.delete(f"/api/v1/events/{event_id}", headers=auth)
    response = await client.post(
        f"/api/v1/events/{event_id}/uploads",
        json={"files": [describe(b"late")]},
        headers=with_key(auth),
    )
    assert response.status_code == 409


async def test_photo_list_filters_by_status(client: AsyncClient, auth: dict[str, str]) -> None:
    event_id = await new_event(client, auth)
    await client.post(
        f"/api/v1/events/{event_id}/uploads",
        json={"files": [describe(b"a"), describe(b"b", "b.jpg")]},
        headers=with_key(auth),
    )
    waiting = await client.get(
        f"/api/v1/events/{event_id}/photos?status=awaiting_upload", headers=auth
    )
    assert len(waiting.json()["items"]) == 2
    assert all(item["view_url"] is None for item in waiting.json()["items"])

    indexed = await client.get(f"/api/v1/events/{event_id}/photos?status=indexed", headers=auth)
    assert indexed.json()["items"] == []


async def test_drive_import_accepts_a_folder_link_and_is_idempotent(
    client: AsyncClient, auth: dict[str, str]
) -> None:
    event_id = await new_event(client, auth)
    url = f"/api/v1/events/{event_id}/imports/drive"
    link = "https://drive.google.com/drive/folders/1AbCdEfGhIjKlMnOp_qrs-TUV?usp=sharing"
    headers = with_key(auth)

    started = await client.post(url, json={"folder": link}, headers=headers)
    assert started.status_code == 202
    job = started.json()
    assert job["drive_folder_id"] == "1AbCdEfGhIjKlMnOp_qrs-TUV"
    assert job["status"] == "queued"

    retry = await client.post(url, json={"folder": link}, headers=headers)
    assert retry.json()["id"] == job["id"]

    fetched = await client.get(f"/api/v1/imports/{job['id']}", headers=auth)
    assert fetched.json()["status"] == "queued"


async def test_drive_import_rejects_things_that_are_not_folders(
    client: AsyncClient, auth: dict[str, str]
) -> None:
    event_id = await new_event(client, auth)
    response = await client.post(
        f"/api/v1/events/{event_id}/imports/drive",
        json={"folder": "https://example.com/not drive"},
        headers=with_key(auth),
    )
    assert response.status_code == 422
