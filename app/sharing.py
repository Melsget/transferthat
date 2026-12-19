"""Business logic for creating and retrieving temporary shares."""

from __future__ import annotations

import json
import re
import secrets
import time
from typing import Any

from app.config import Settings
from app.storage import RedisStore


CODE_PATTERN = re.compile(r"^[0-9]{4,12}$")
TOKEN_PATTERN = re.compile(r"^(?:[A-Za-z0-9_-]{12}|[A-Za-z0-9_-]{32})$")


class ShareError(RuntimeError):
    """Raised when a share cannot be created or validated."""


class ShareService:
    def __init__(
        self,
        store: RedisStore,
        settings: Settings,
    ) -> None:
        self.store = store
        self.settings = settings

    async def create_share(self, text: str) -> dict[str, Any]:
        if not isinstance(text, str) or not text.strip():
            raise ShareError(
                "Enter some text before creating a share."
            )

        if len(text) > self.settings.max_text_length:
            raise ShareError(
                f"Text is too long. The limit is "
                f"{self.settings.max_text_length:,} characters."
            )

        return await self._create_record({"text": text})

    async def create_file_share(
        self,
        object_key: str,
        filename: str,
        file_size: int,
    ) -> dict[str, Any]:
        if (
            not object_key.startswith("files/")
            or not filename
            or not isinstance(file_size, int)
            or file_size <= 0
        ):
            raise ShareError("The file details are invalid.")

        return await self._create_record({
            "type": "file",
            "object_key": object_key,
            "filename": filename,
            "file_size": file_size,
        })

    async def _create_record(
        self,
        content: dict[str, Any],
    ) -> dict[str, Any]:
        now = int(time.time())
        expires_at = now + self.settings.share_ttl_seconds

        for _ in range(12):
            token = secrets.token_urlsafe(9)
            number = secrets.randbelow(10 ** self.settings.code_length)
            code = f"{number:0{self.settings.code_length}d}"

            record = {
                "token": token,
                "code": code,
                "created_at": now,
                "expires_at": expires_at,
                **content,
            }

            encoded = json.dumps(
                record,
                ensure_ascii=False,
                separators=(",", ":"),
            )

            created = await self.store.create_share(
                token=token,
                code=code,
                payload=encoded,
                ttl=self.settings.share_ttl_seconds,
            )

            if created:
                return record

        raise ShareError(
            "A unique share could not be created. Please try again."
        )

    async def get_by_token(
        self,
        token: str,
    ) -> dict[str, Any] | None:
        if not TOKEN_PATTERN.fullmatch(token):
            return None

        return await self.store.get_by_token(token)

    async def get_by_code(
        self,
        code: str,
    ) -> dict[str, Any] | None:
        if not CODE_PATTERN.fullmatch(code):
            return None

        return await self.store.get_by_code(code)
