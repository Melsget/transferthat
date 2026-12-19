"""Small Upstash Redis REST client and the app's storage operations."""

from __future__ import annotations

import json
import logging
from typing import Any

import httpx

logger = logging.getLogger(__name__)


class StorageError(RuntimeError):
    """Raised when a Redis request fails."""


_CREATE_SHARE_SCRIPT = """
if redis.call('EXISTS', KEYS[1]) == 1 or redis.call('EXISTS', KEYS[2]) == 1 then
    return 0
end

redis.call('SET', KEYS[1], ARGV[1], 'EX', ARGV[2])
redis.call('SET', KEYS[2], ARGV[3], 'EX', ARGV[2])

return 1
"""


_RATE_LIMIT_SCRIPT = """
local count = redis.call('INCR', KEYS[1])

if count == 1 then
    redis.call('EXPIRE', KEYS[1], ARGV[1])
end

return count
"""


_FILE_EXPIRY_KEY = "tt:{file-expiry}:index"


class RedisStore:
    """Redis storage using Upstash's HTTPS REST interface."""

    def __init__(self, rest_url: str, rest_token: str) -> None:
        self._url = rest_url.rstrip("/")

        self._client = httpx.AsyncClient(
            headers={
                "Authorization": f"Bearer {rest_token}"
            },
            timeout=httpx.Timeout(8.0, connect=5.0),
        )

    async def execute(self, *command: Any) -> Any:
        try:
            response = await self._client.post(
                self._url,
                json=list(command),
            )

            response.raise_for_status()
            payload = response.json()

        except (httpx.HTTPError, ValueError):
            raise StorageError(
                "The temporary storage service is unavailable."
            ) from None

        if not isinstance(payload, dict) or "error" in payload:
            logger.warning(
                "Redis command returned an error response."
            )

            raise StorageError(
                "The temporary storage service could not complete the request."
            )

        return payload.get("result")

    async def create_share(
        self,
        token: str,
        code: str,
        payload: str,
        ttl: int,
    ) -> bool:
        result = await self.execute(
            "EVAL",
            _CREATE_SHARE_SCRIPT,
            2,
            self._share_key(token),
            self._code_key(code),
            payload,
            ttl,
            token,
        )

        return int(result or 0) == 1

    async def get_by_token(
        self,
        token: str,
    ) -> dict[str, Any] | None:
        raw_value = await self.execute(
            "GET",
            self._share_key(token),
        )

        return self._decode_share(raw_value)

    async def get_by_code(
        self,
        code: str,
    ) -> dict[str, Any] | None:
        token = await self.execute(
            "GET",
            self._code_key(code),
        )

        if not token:
            return None

        share = await self.get_by_token(str(token))

        if share is None:
            # Clean up an index if its original record is missing.
            await self.execute(
                "DEL",
                self._code_key(code),
            )

        return share

    async def allow_request(
        self,
        key: str,
        window_seconds: int,
        maximum: int,
    ) -> bool:
        count = await self.execute(
            "EVAL",
            _RATE_LIMIT_SCRIPT,
            1,
            key,
            window_seconds,
        )

        return int(count or 0) <= maximum

    async def track_file_expiry(
        self,
        object_key: str,
        expires_at: int,
    ) -> None:
        await self.execute(
            "ZADD",
            _FILE_EXPIRY_KEY,
            int(expires_at),
            object_key,
        )

    async def get_expired_file_objects(
        self,
        now: int,
        limit: int = 25,
    ) -> list[str]:
        result = await self.execute(
            "ZRANGEBYSCORE",
            _FILE_EXPIRY_KEY,
            "-inf",
            int(now),
            "LIMIT",
            0,
            max(1, min(int(limit), 100)),
        )

        return [str(item) for item in (result or [])]

    async def remove_file_expiry(self, object_key: str) -> None:
        await self.execute(
            "ZREM",
            _FILE_EXPIRY_KEY,
            object_key,
        )

    async def claim_update(self, update_id: int) -> bool:
        result = await self.execute(
            "SET",
            f"tt:updates:{update_id}",
            "processing",
            "EX",
            300,
            "NX",
        )

        return result == "OK"

    async def complete_update(self, update_id: int) -> None:
        await self.execute(
            "SET",
            f"tt:updates:{update_id}",
            "done",
            "EX",
            604800,
        )

    async def release_update(self, update_id: int) -> None:
        await self.execute(
            "DEL",
            f"tt:updates:{update_id}",
        )

    async def ping(self) -> bool:
        return str(
            await self.execute("PING")
        ).upper() == "PONG"

    async def close(self) -> None:
        await self._client.aclose()

    @staticmethod
    def _share_key(token: str) -> str:
        # The shared hash tag keeps both keys in the same Redis Cluster slot.
        return f"tt:{{shares}}:token:{token}"

    @staticmethod
    def _code_key(code: str) -> str:
        return f"tt:{{shares}}:code:{code}"

    @staticmethod
    def _decode_share(
        raw_value: Any,
    ) -> dict[str, Any] | None:
        if raw_value is None:
            return None

        try:
            value = json.loads(raw_value)

        except (TypeError, json.JSONDecodeError) as exc:
            logger.warning(
                "A stored share could not be decoded."
            )

            raise StorageError(
                "A stored share could not be read."
            ) from exc

        return value if isinstance(value, dict) else None
