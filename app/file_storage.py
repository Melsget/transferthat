"""Private Supabase Storage adapter for temporary file shares."""

from __future__ import annotations

import logging
import re
import time
import unicodedata
from collections.abc import Awaitable, Callable
from urllib.parse import quote, urlencode, urlsplit

import httpx

logger = logging.getLogger(__name__)


class FileStorageError(RuntimeError):
    """Raised when a Supabase Storage operation fails."""


def sanitize_filename(filename: str | None) -> str:
    """Keep a user-friendly filename without paths or control characters."""
    value = unicodedata.normalize("NFKC", filename or "shared-file")
    value = value.replace("\\", "/").split("/")[-1]
    value = "".join(character for character in value if character.isprintable())
    value = value.strip(" .")

    if not value:
        return "shared-file"

    return value[:180]


class SupabaseFileStorage:
    """Uploads, signs and deletes objects in a private Supabase bucket."""

    def __init__(
        self,
        project_url: str,
        supabase_api_key: str,
        bucket: str,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        try:
            parsed_url = urlsplit(project_url)
            hostname = parsed_url.hostname
            parsed_url.port
        except ValueError:
            hostname = None
            parsed_url = None

        if (
            parsed_url is None
            or parsed_url.scheme not in {"http", "https"}
            or not parsed_url.netloc
            or not hostname
            or any(character.isspace() for character in parsed_url.netloc)
            or any(character in hostname for character in "<>{}")
            or parsed_url.username
            or parsed_url.password
            or parsed_url.path not in {"", "/"}
            or parsed_url.query
            or parsed_url.fragment
        ):
            raise ValueError(
                "SUPABASE_URL must be an HTTP or HTTPS project origin."
            )

        self.bucket = bucket
        self._storage_url = f"{project_url.rstrip('/')}/storage/v1"
        self._headers = {
            "apikey": supabase_api_key,
        }

        # Legacy service_role values are JWTs and can also be sent as Bearer.
        # New sb_secret_ keys are not JWTs and must only be sent as apikey.
        if not supabase_api_key.startswith("sb_secret_"):
            self._headers["Authorization"] = f"Bearer {supabase_api_key}"
        self._client = client or httpx.AsyncClient(
            headers=self._headers,
            timeout=httpx.Timeout(45.0, connect=10.0),
        )

    def _object_url(self, object_key: str) -> str:
        bucket = quote(self.bucket, safe="")
        key = quote(object_key, safe="/")
        return f"{self._storage_url}/object/{bucket}/{key}"

    async def upload_object(
        self,
        object_key: str,
        content: bytes,
    ) -> None:
        try:
            response = await self._client.post(
                self._object_url(object_key),
                content=content,
                headers={
                    **self._headers,
                    "Content-Type": "application/octet-stream",
                    "x-upsert": "false",
                    "cache-control": "0",
                },
            )
            response.raise_for_status()
        except httpx.HTTPError as exc:
            logger.exception("Supabase Storage file upload failed.")
            raise FileStorageError(
                "The file storage service could not save this file."
            ) from exc

    async def download_object(
        self,
        object_key: str,
        maximum_size: int,
        progress_callback: Callable[[int, int | None], Awaitable[None]] | None = None,
    ) -> bytes:
        """Download one private object, enforcing the limit while streaming."""
        content = bytearray()

        try:
            async with self._client.stream(
                "GET",
                self._object_url(object_key),
                headers=self._headers,
                timeout=httpx.Timeout(120.0, connect=10.0),
            ) as response:
                response.raise_for_status()

                try:
                    total_size = int(response.headers.get("content-length", ""))
                except (TypeError, ValueError):
                    total_size = None

                if total_size is not None and total_size > maximum_size:
                    raise FileStorageError(
                        "The stored file exceeds the configured download limit."
                    )

                async for chunk in response.aiter_bytes():
                    if len(content) + len(chunk) > maximum_size:
                        raise FileStorageError(
                            "The stored file exceeds the configured download limit."
                        )

                    content.extend(chunk)

                    if progress_callback is not None:
                        await progress_callback(len(content), total_size)

        except httpx.HTTPError as exc:
            logger.exception("Supabase Storage file download failed.")
            raise FileStorageError(
                "The file storage service could not provide this file."
            ) from exc

        if not content:
            raise FileStorageError("The stored file is empty.")

        return bytes(content)

    async def create_download_url(
        self,
        object_key: str,
        filename: str,
        expires_in: int = 300,
    ) -> str:
        bucket = quote(self.bucket, safe="")
        key = quote(object_key, safe="/")
        endpoint = f"{self._storage_url}/object/sign/{bucket}/{key}"

        try:
            response = await self._client.post(
                endpoint,
                json={
                    "expiresIn": min(max(int(expires_in), 1), 604800),
                },
                headers=self._headers,
            )
            response.raise_for_status()
            payload = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            logger.exception("Supabase Storage signed URL request failed.")
            raise FileStorageError(
                "The file download could not be prepared."
            ) from exc

        signed_path = (
            payload.get("signedURL")
            if isinstance(payload, dict)
            else None
        )

        if not isinstance(signed_path, str) or not signed_path:
            raise FileStorageError(
                "Supabase Storage did not return a download URL."
            )

        if signed_path.startswith("http://") or signed_path.startswith("https://"):
            signed_url = signed_path
        else:
            signed_url = f"{self._storage_url}{signed_path}"

        download_query = urlencode({"download": filename})
        separator = "&" if "?" in signed_url else "?"
        return f"{signed_url}{separator}{download_query}"

    async def delete_object(self, object_key: str) -> None:
        bucket = quote(self.bucket, safe="")

        try:
            response = await self._client.request(
                "DELETE",
                f"{self._storage_url}/object/{bucket}",
                json={"prefixes": [object_key]},
                headers=self._headers,
            )
            response.raise_for_status()
        except httpx.HTTPError as exc:
            logger.exception("Supabase Storage file cleanup failed.")
            raise FileStorageError(
                "The temporary file could not be cleaned up."
            ) from exc

    async def close(self) -> None:
        await self._client.aclose()


async def cleanup_expired_files(
    store,
    file_storage: SupabaseFileStorage,
    limit: int = 25,
) -> int:
    """Delete expired objects from Supabase using Redis as a small expiry queue."""
    try:
        expired_keys = await store.get_expired_file_objects(
            int(time.time()),
            limit,
        )
    except Exception:
        logger.exception("Could not read the expired-file cleanup queue.")
        return 0

    deleted = 0

    for object_key in expired_keys:
        try:
            await file_storage.delete_object(object_key)
            await store.remove_file_expiry(object_key)
            deleted += 1
        except Exception:
            logger.exception(
                "Could not clean up expired file object %s.",
                object_key,
            )

    return deleted
