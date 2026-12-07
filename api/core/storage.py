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
