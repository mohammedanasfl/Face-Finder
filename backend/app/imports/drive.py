"""A small Google Drive API v3 client: list a public folder and download its photos.

It needs only an API key (no user login), so it works for folders shared as
"Anyone with the link". The key is sent in the X-Goog-Api-Key header rather than
the URL, so it never shows up in logs.

Drive returns at most 1000 files per request plus a `nextPageToken` for the rest,
so listing a big folder means asking page after page ("pagination").
"""

import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass

import httpx

log = logging.getLogger(__name__)

API = "https://www.googleapis.com/drive/v3"
FOLDER_TYPE = "application/vnd.google-apps.folder"
# Drive's file types we import, and the content type we store them as.
SUPPORTED_TYPES = {
    "image/jpeg": "image/jpeg",
    "image/png": "image/png",
    "image/webp": "image/webp",
    "image/heic": "image/heic",
    "image/heif": "image/heic",
}


class DriveError(Exception):
    pass


class PermanentDriveError(DriveError):
    """Something the organizer or the server admin must fix. Retrying won't help."""


class FolderNotFoundError(PermanentDriveError):
    """The folder doesn't exist or isn't shared publicly."""


class ApiKeyRejectedError(PermanentDriveError):
    """Google refused our API key (disabled API, key restrictions, blocked project...)."""


# Reasons Google gives when the problem is the API key or its Cloud project,
# not the folder. (Google returns them for every API, so they're worth telling apart.)
KEY_PROBLEMS = {
    "API_KEY_INVALID",
    "API_KEY_SERVICE_BLOCKED",
    "API_KEY_HTTP_REFERRER_BLOCKED",
    "API_KEY_IP_ADDRESS_BLOCKED",
    "API_KEY_ANDROID_APP_BLOCKED",
    "API_KEY_IOS_APP_BLOCKED",
    "SERVICE_DISABLED",
    "CONSUMER_INVALID",
    "ACCESS_DENIED",
    "keyInvalid",
    "accessNotConfigured",
}


class FileSkippedError(DriveError):
    """One file can't be imported (too big, no access...). The rest carry on."""


@dataclass
class DriveFile:
    id: str
    name: str
    content_type: str
    size: int | None


class DriveClient:
    def __init__(self, api_key: str, http: httpx.AsyncClient) -> None:
        self.http = http
        self.headers = {"X-Goog-Api-Key": api_key}

    async def list_photos(self, folder_id: str, max_files: int) -> AsyncIterator[DriveFile]:
        """Every supported photo in the folder and its subfolders, up to max_files."""
        await self._check_folder(folder_id)
        folders = [folder_id]
        seen_folders = {folder_id}  # shortcuts can make folder loops; visit each once
        found = 0
        while folders:
            current = folders.pop()
            async for item in self._list_children(current):
                if item["mimeType"] == FOLDER_TYPE:
                    if item["id"] not in seen_folders:
                        seen_folders.add(item["id"])
                        folders.append(item["id"])
                elif item["mimeType"] in SUPPORTED_TYPES:
                    yield DriveFile(
                        id=item["id"],
                        name=item.get("name", "untitled")[:255],
                        content_type=SUPPORTED_TYPES[item["mimeType"]],
                        size=int(item["size"]) if "size" in item else None,
                    )
                    found += 1
                    if found >= max_files:
                        log.warning("folder %s: stopped at %d files", folder_id, max_files)
                        return

    async def _check_folder(self, folder_id: str) -> None:
        response = await self.http.get(
            f"{API}/files/{folder_id}",
            params={"fields": "id,mimeType", "supportsAllDrives": "true"},
            headers=self.headers,
        )
        _raise_if_key_rejected(response)
        if response.status_code in (403, 404):
            raise FolderNotFoundError(
                "Drive folder not found. Check the link, and share the folder as "
                "'Anyone with the link can view'."
            )
        _raise_for_status(response)
        if response.json().get("mimeType") != FOLDER_TYPE:
            raise FolderNotFoundError("This Drive link points to a file, not a folder.")

    async def _list_children(self, folder_id: str) -> AsyncIterator[dict[str, str]]:
        page_token: str | None = None
        while True:
            params = {
                "q": f"'{folder_id}' in parents and trashed = false",
                "fields": "nextPageToken, files(id, name, mimeType, size)",
                "pageSize": "1000",
                "supportsAllDrives": "true",
                "includeItemsFromAllDrives": "true",
            }
            if page_token:
                params["pageToken"] = page_token
            response = await self.http.get(f"{API}/files", params=params, headers=self.headers)
            _raise_for_status(response)
            body = response.json()
            for item in body.get("files", []):
                yield item
            page_token = body.get("nextPageToken")
            if not page_token:
                return

    async def download(self, file: DriveFile, max_bytes: int) -> bytes:
        if file.size is not None and file.size > max_bytes:
            raise FileSkippedError(f"{file.name} is larger than the upload limit")
        async with self.http.stream(
            "GET",
            f"{API}/files/{file.id}",
            params={"alt": "media", "supportsAllDrives": "true"},
            headers=self.headers,
        ) as response:
            if response.status_code in (400, 403):
                await response.aread()  # a streamed response's body must be read first
                _raise_if_key_rejected(response)
            if response.status_code in (403, 404):
                raise FileSkippedError(f"{file.name}: no access ({response.status_code})")
            _raise_for_status(response)
            chunks = []
            received = 0
            async for chunk in response.aiter_bytes():
                received += len(chunk)
                if received > max_bytes:  # don't trust the listed size alone
                    raise FileSkippedError(f"{file.name} is larger than the upload limit")
                chunks.append(chunk)
        return b"".join(chunks)


def _error_reasons(response: httpx.Response) -> set[str]:
    """The machine-readable reasons in a Google error response (both formats)."""
    try:
        error = response.json().get("error", {})
    except ValueError:
        return set()
    if not isinstance(error, dict):
        return set()
    reasons = {d.get("reason") for d in error.get("details", []) if isinstance(d, dict)}
    reasons |= {e.get("reason") for e in error.get("errors", []) if isinstance(e, dict)}
    return {r for r in reasons if isinstance(r, str)}


def _raise_if_key_rejected(response: httpx.Response) -> None:
    if response.status_code not in (400, 403):
        return
    problem = _error_reasons(response) & KEY_PROBLEMS
    if problem:
        raise ApiKeyRejectedError(
            f"Google rejected the server's API key ({', '.join(sorted(problem))}). "
            "Check GOOGLE_API_KEY, that the Drive API is enabled in the key's Google Cloud "
            "project, and the key's restrictions."
        )


def _raise_for_status(response: httpx.Response) -> None:
    _raise_if_key_rejected(response)
    if response.status_code == 429 or response.status_code >= 500:
        # Rate-limited or a Google hiccup: worth retrying the whole job later.
        raise DriveError(f"Google Drive answered {response.status_code}; will retry")
    if response.status_code >= 400:
        raise DriveError(f"Google Drive answered {response.status_code}")
