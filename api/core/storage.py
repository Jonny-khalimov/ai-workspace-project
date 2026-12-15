"""Supabase Storage client that acts AS THE USER.

Every call sends the user's own access token, so Storage's RLS policies decide
what is allowed (the same idea as `user_connection` for the database).
We never use the service-role key here.
"""

import json
from typing import Any
from urllib.parse import quote

import httpx
from fastapi import Request


class StorageError(Exception):
    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(f"Storage error {status_code}: {message}")
        self.status_code = status_code
        self.message = message


class StorageNotFoundError(StorageError):
    """The object does not exist OR the user may not see it (Storage does not say which)."""


class StorageClient:
    def __init__(self, base_url: str, api_key: str, bucket: str, *, timeout_s: float = 60.0) -> None:
        self._base = f"{base_url.rstrip('/')}/storage/v1/object"
        self._bucket = bucket
        self._api_key = api_key  # the PUBLIC (publishable) key; the user's token carries the identity
        self._http = httpx.AsyncClient(timeout=timeout_s)

    async def aclose(self) -> None:
        await self._http.aclose()

    def _headers(self, access_token: str, **extra: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {access_token}", "apikey": self._api_key, **extra}

    def _url(self, *parts: str) -> str:
        return "/".join([self._base, *(quote(p, safe="/") for p in parts)])

    async def upload(
        self, path: str, data: bytes, *, content_type: str, access_token: str, upsert: bool = False
    ) -> None:
        response = await self._http.post(
            self._url(self._bucket, path),
            content=data,
            headers=self._headers(
                access_token, **{"Content-Type": content_type, "x-upsert": "true" if upsert else "false"}
            ),
        )
        _raise_for_status(response)

    async def download(self, path: str, *, access_token: str) -> bytes:
        response = await self._http.get(self._url("authenticated", self._bucket, path), headers=self._headers(access_token))
        _raise_for_status(response)
        return response.content

    async def download_head(self, path: str, size: int, *, access_token: str) -> tuple[bytes, int]:
        """The first `size` bytes and the total size: enough to check the type of a big file."""
        response = await self._http.get(
            self._url("authenticated", self._bucket, path), headers=self._headers(access_token, Range=f"bytes=0-{size - 1}")
        )
        _raise_for_status(response)
        total = response.headers.get("content-range", "").rpartition("/")[2]
        return response.content[:size], int(total) if total.isdigit() else len(response.content)

    async def create_signed_upload_url(self, path: str, *, access_token: str) -> str:
        """A URL that accepts ONE upload to exactly this path, valid for 2 hours (fixed by Supabase).

        The browser sends the file straight to Storage, so big files never pass through this API
        (Cloud Run refuses request bodies above 32 MB). Created AS THE USER: Storage checks the
        INSERT policy for this path now, and signs only if it allows the upload."""
        response = await self._http.post(self._url("upload", "sign", self._bucket, path), headers=self._headers(access_token))
        _raise_for_status(response)
        signed = str(response.json().get("url") or "")
        if not signed:
            raise StorageError(502, "Storage returned no signed upload URL")
        return f"{self._base.removesuffix('/object')}{signed}"

    async def create_signed_url(
        self, path: str, *, expires_in_s: int, access_token: str, download_name: str | None = None
    ) -> str:
        """A short-lived URL anyone holding it can open (the browser needs no token).

        Created AS THE USER: Storage checks the user's SELECT policy on the object first, so a
        user can only get links for files they could read anyway. `download_name` makes the
        browser save the file under that name instead of showing it.
        """
        response = await self._http.post(
            self._url("sign", self._bucket, path),
            json={"expiresIn": expires_in_s},
            headers=self._headers(access_token),
        )
        _raise_for_status(response)
        signed = str(response.json().get("signedURL") or response.json().get("signedUrl") or "")
        if not signed:
            raise StorageError(502, "Storage returned no signed URL")
        url = f"{self._base.removesuffix('/object')}{signed}"
        if download_name:
            url += ("&" if "?" in url else "?") + "download=" + quote(download_name, safe="")
        return url

    async def remove(self, paths: list[str], *, access_token: str) -> None:
        response = await self._http.request(
            "DELETE",
            self._url(self._bucket),
            json={"prefixes": paths},
            headers=self._headers(access_token),
        )
        _raise_for_status(response)


def _raise_for_status(response: httpx.Response) -> None:
    if response.is_success:
        return
    # Supabase Storage often answers HTTP 400 with the "real" status inside the body.
    body: dict[str, Any] = {}
    try:
        parsed = response.json()
        body = parsed if isinstance(parsed, dict) else {}
    except json.JSONDecodeError:
        pass
    status = int(body.get("statusCode") or response.status_code)
    message = str(body.get("message") or body.get("error") or response.reason_phrase)[:300]
    if status == 404 or body.get("error") == "not_found":
        raise StorageNotFoundError(404, message)
    raise StorageError(status, message)


def get_storage(request: Request) -> StorageClient:
    """FastAPI dependency: the shared client created in the app's lifespan."""
    storage: StorageClient = request.app.state.storage
    return storage


def get_meeting_storage(request: Request) -> StorageClient:
    """The client for the "meetings" bucket (recordings)."""
    storage: StorageClient = request.app.state.meeting_storage
    return storage
