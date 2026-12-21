"""Photo storage on any S3-compatible service (SeaweedFS locally, Cloudflare R2 in production).

Photos never pass through our API:
  * Upload: the API creates a *presigned* URL, a link that allows exactly one PUT
    of one file for a few minutes. The browser sends the file straight to storage.
  * Viewing: the API creates a presigned GET URL that expires, so the bucket can
    stay private and old links stop working.

boto3 is a synchronous library. Creating presigned URLs is pure computation (no
network), so it is fine to call from async code. The functions that do network
I/O (upload, download, delete) must be called with `await asyncio.to_thread(...)`
from async code, so they don't block other requests while they wait.
"""

from functools import lru_cache
from typing import Any
from urllib.parse import quote

import boto3
from botocore.client import Config
from botocore.exceptions import ClientError

from app.config import get_settings


def _make_client(endpoint_url: str) -> Any:
    settings = get_settings()
    return boto3.client(
        "s3",
        endpoint_url=endpoint_url,
        region_name=settings.s3_region,
        aws_access_key_id=settings.s3_access_key,
        aws_secret_access_key=settings.s3_secret_key.get_secret_value(),
        # Path-style URLs (http://host/bucket/key) work with every S3-compatible server.
        config=Config(signature_version="s3v4", s3={"addressing_style": "path"}),
    )


@lru_cache
def _client() -> Any:
    """Client for the backend's own calls to storage."""
    return _make_client(get_settings().s3_endpoint_url)


@lru_cache
def _public_client() -> Any:
    """Client used only to sign URLs for browsers.

    A presigned URL includes the host name in its signature, so it must be signed
    with the address the *browser* will use.
    """
    return _make_client(get_settings().s3_public_endpoint_url)


def ensure_bucket() -> None:
    """Create the photo bucket if it does not exist yet (safe to call repeatedly)."""
    bucket = get_settings().s3_bucket
    try:
        _client().head_bucket(Bucket=bucket)
    except ClientError:
        _client().create_bucket(Bucket=bucket)


def presigned_upload_url(key: str, content_type: str) -> str:
    """A URL the browser can PUT one file to. It must send the same Content-Type."""
    settings = get_settings()
    return str(
        _public_client().generate_presigned_url(
            "put_object",
            Params={"Bucket": settings.s3_bucket, "Key": key, "ContentType": content_type},
            ExpiresIn=settings.presigned_url_ttl_s,
        )
    )


def presigned_download_url(key: str, download_as: str | None = None) -> str:
    """A temporary URL for viewing one photo.

    With `download_as`, the browser saves the file under that name instead of
    showing it (the URL asks storage to send a Content-Disposition header).
    """
    settings = get_settings()
    params = {"Bucket": settings.s3_bucket, "Key": key}
    if download_as:
        # A plain-ASCII name for old browsers, plus the real (UTF-8) name (RFC 6266).
        ascii_name = download_as.encode("ascii", "replace").decode().replace("?", "_")
        ascii_name = ascii_name.replace('"', "")
        params["ResponseContentDisposition"] = (
            f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(download_as)}"
        )
    return str(
        _public_client().generate_presigned_url(
            "get_object", Params=params, ExpiresIn=settings.presigned_url_ttl_s
        )
    )


def thumbnail_key(key: str) -> str:
    """Where the small preview of a photo is stored."""
    return f"thumbs/{key}.jpg"


def object_size(key: str) -> int | None:
    """Size in bytes of a stored file, or None if it was never uploaded."""
    try:
        head = _client().head_object(Bucket=get_settings().s3_bucket, Key=key)
    except ClientError:
        return None
    return int(head["ContentLength"])


def upload_bytes(key: str, data: bytes, content_type: str) -> None:
    _client().put_object(
        Bucket=get_settings().s3_bucket, Key=key, Body=data, ContentType=content_type
    )


def download_bytes(key: str) -> bytes:
    response = _client().get_object(Bucket=get_settings().s3_bucket, Key=key)
    return bytes(response["Body"].read())


def delete_objects(keys: list[str]) -> None:
    """Delete many files. S3 accepts at most 1000 keys per request, so we batch."""
    bucket = get_settings().s3_bucket
    for start in range(0, len(keys), 1000):
        batch = keys[start : start + 1000]
        _client().delete_objects(
            Bucket=bucket, Delete={"Objects": [{"Key": key} for key in batch], "Quiet": True}
        )
