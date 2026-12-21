"""Tests for photo storage against the local S3 server (SeaweedFS).

These prove the browser flow works: a presigned URL accepts exactly the upload we
signed for, and a presigned GET URL serves the file back.
"""

import asyncio
import uuid

import httpx
import pytest

from app.photos import storage


@pytest.fixture(scope="module", autouse=True)
def bucket() -> None:
    storage.ensure_bucket()


async def test_browser_style_upload_and_download_with_presigned_urls() -> None:
    key = f"tests/{uuid.uuid4()}.jpg"
    data = b"\xff\xd8fake-jpeg-bytes"

    async with httpx.AsyncClient() as browser:
        put = await browser.put(
            storage.presigned_upload_url(key, "image/jpeg"),
            content=data,
            headers={"Content-Type": "image/jpeg"},
        )
        assert put.status_code == 200

        assert await asyncio.to_thread(storage.object_size, key) == len(data)

        get = await browser.get(storage.presigned_download_url(key))
        assert get.status_code == 200
        assert get.content == data

    await asyncio.to_thread(storage.delete_objects, [key])
    assert await asyncio.to_thread(storage.object_size, key) is None


async def test_presigned_upload_rejects_a_different_content_type() -> None:
    # The signature covers the Content-Type, so a URL meant for a JPEG can't be
    # reused to upload, say, an HTML page.
    key = f"tests/{uuid.uuid4()}.jpg"
    async with httpx.AsyncClient() as browser:
        put = await browser.put(
            storage.presigned_upload_url(key, "image/jpeg"),
            content=b"<html>",
            headers={"Content-Type": "text/html"},
        )
    assert put.status_code == 403
    assert await asyncio.to_thread(storage.object_size, key) is None


async def test_missing_file_has_no_size() -> None:
    assert await asyncio.to_thread(storage.object_size, "tests/never-uploaded.jpg") is None
