"""Where uploaded images are kept.

The rest of the API only knows image *paths* ("<tenant>/<store>/<id>.jpg").
This module saves the bytes and turns a path into a public URL, so the image
host can change without touching stored data.
"""

import asyncio
from functools import lru_cache
from pathlib import Path
from typing import Protocol

import httpx

from app.core.config import Settings, get_settings


class StorageError(Exception):
    """The image host refused or could not be reached."""


class MediaStorage(Protocol):
    async def save(self, path: str, data: bytes, content_type: str) -> None: ...

    def public_url(self, path: str) -> str: ...


class LocalStorage:
    """Files in a folder, served by the API at /media. For development and tests."""

    def __init__(self, directory: Path, base_url: str) -> None:
        self._directory = directory
        self._base_url = base_url.rstrip("/")

    async def save(self, path: str, data: bytes, content_type: str) -> None:
        target = self._directory / path
        await asyncio.to_thread(self._write, target, data)

    @staticmethod
    def _write(target: Path, data: bytes) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)

    def public_url(self, path: str) -> str:
        return f"{self._base_url}/{path}"


class SupabaseStorage:
    """A public bucket in Supabase Storage."""

    def __init__(
        self,
        *,
        supabase_url: str,
        service_key: str,
        bucket: str,
        base_url: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        root = supabase_url.rstrip("/")
        self._upload_url = f"{root}/storage/v1/object/{bucket}"
        self._base_url = (base_url or f"{root}/storage/v1/object/public/{bucket}").rstrip("/")
        self._service_key = service_key
        self._transport = transport

    async def save(self, path: str, data: bytes, content_type: str) -> None:
        headers = {
            "Authorization": f"Bearer {self._service_key}",
            "Content-Type": content_type,
            # Paths are unique per upload, so images can be cached for a long time.
            "Cache-Control": "max-age=31536000",
        }
        try:
            async with httpx.AsyncClient(transport=self._transport, timeout=30) as client:
                response = await client.post(
                    f"{self._upload_url}/{path}", content=data, headers=headers
                )
        except httpx.HTTPError as exc:
            raise StorageError(f"image host not reachable: {type(exc).__name__}") from exc
        if response.status_code >= 300:
            raise StorageError(f"image host answered {response.status_code}")

    def public_url(self, path: str) -> str:
        return f"{self._base_url}/{path}"


def build_storage(settings: Settings) -> MediaStorage:
    if settings.media_backend == "supabase":
        if not settings.supabase_url or settings.supabase_service_key is None:
            raise RuntimeError(
                "MEDIA_BACKEND=supabase needs SUPABASE_URL and SUPABASE_SERVICE_KEY to be set."
            )
        return SupabaseStorage(
            supabase_url=settings.supabase_url,
            service_key=settings.supabase_service_key.get_secret_value(),
            bucket=settings.media_bucket,
            base_url=settings.media_public_base_url,
        )
    return LocalStorage(
        Path(settings.media_local_dir),
        settings.media_public_base_url or "http://localhost:8000/media",
    )


@lru_cache
def get_media_storage() -> MediaStorage:
    return build_storage(get_settings())
