"""Telegram Bot API client and automatic message handling."""

from __future__ import annotations

import html
import logging
import time
from typing import Any

import httpx

from app.config import Settings
from app.security import (
    CODE_INPUT_PATTERN,
    extract_share_token,
    fingerprint,
)
from app.sharing import ShareService
from app.storage import RedisStore

logger = logging.getLogger(__name__)


class TelegramError(RuntimeError):
    """Raised when Telegram rejects an API request."""


class TelegramClient:
    def __init__(self, bot_token: str) -> None:
        self._base_url = f"https://api.telegram.org/bot{bot_token}"

        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(20.0, connect=8.0)
        )

    async def call(
        self,
        method: str,
        data: dict[str, Any],
    ) -> Any:
        try:
            response = await self._client.post(
                f"{self._base_url}/{method}",
                json=data,
            )

            response.raise_for_status()
            payload = response.json()

        except (httpx.HTTPError, ValueError):
            raise TelegramError(
                f"Telegram request failed: {method}"
            ) from None

        if not isinstance(payload, dict) or not payload.get("ok"):
            description = (
                payload.get("description", "Unknown Telegram error")
                if isinstance(payload, dict)
                else "Invalid Telegram response"
            )

            raise TelegramError(
                f"Telegram rejected {method}: {description}"
            )

        return payload.get("result")

    async def send_message(
        self,
        chat_id: int,
        text: str,
        reply_markup: dict[str, Any] | None = None,
    ) -> None:
        payload = {
            "chat_id": chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }

        if reply_markup is not None:
            payload["reply_markup"] = reply_markup

        await self.call(
            "sendMessage",
            payload,
        )

    async def delete_message(
        self,
        chat_id: int,
        message_id: int,
    ) -> None:
        await self.call(
            "deleteMessage",
            {
                "chat_id": chat_id,
                "message_id": message_id,
            },
        )

    async def send_document(
        self,
        chat_id: int,
        filename: str,
        content: str,
        caption: str,
    ) -> None:
        try:
            response = await self._client.post(
                f"{self._base_url}/sendDocument",
                data={
                    "chat_id": str(chat_id),
                    "caption": caption,
                    "parse_mode": "HTML",
                },
                files={
                    "document": (
                        filename,
                        content.encode("utf-8"),
                        "text/plain; charset=utf-8",
                    )
                },
            )

            response.raise_for_status()
            payload = response.json()

        except (httpx.HTTPError, ValueError):
            raise TelegramError(
                "Telegram document upload failed."
            ) from None

        if not isinstance(payload, dict) or not payload.get("ok"):
            description = (
                payload.get("description", "Unknown Telegram error")
                if isinstance(payload, dict)
                else "Invalid Telegram response"
            )

            raise TelegramError(
                f"Telegram rejected sendDocument: {description}"
            )

    async def set_webhook(
        self,
        url: str,
        secret_token: str,
    ) -> None:
        await self.call(
            "setWebhook",
            {
                "url": url,
                "secret_token": secret_token,
                "allowed_updates": ["message"],
            },
        )

    async def get_webhook_info(self) -> dict[str, Any]:
        result = await self.call("getWebhookInfo", {})
        return result if isinstance(result, dict) else {}

    async def get_me(self) -> dict[str, Any]:
        result = await self.call("getMe", {})
        return result if isinstance(result, dict) else {}

    async def close(self) -> None:
        await self._client.aclose()


class TelegramHandler:
    def __init__(
        self,
        settings: Settings,
        store: RedisStore,
        shares: ShareService,
        telegram: TelegramClient,
    ) -> None:
        self.settings = settings
        self.store = store
        self.shares = shares
        self.telegram = telegram

    async def handle_update(
        self,
        update: dict[str, Any],
    ) -> None:
        message = update.get("message")

        if not isinstance(message, dict):
            return

        chat = message.get("chat") or {}
        chat_id = chat.get("id")

        if not isinstance(chat_id, int):
            return

        if chat.get("type") != "private":
            return

        message_text = message.get("text") or message.get("caption")

        if not isinstance(message_text, str) or not message_text.strip():
            await self.telegram.send_message(
                chat_id,
                "Send or forward a text message, or send a caption with your media. I transfer text only.",
            )
            return

        content = message_text.strip()

        if content in {"/start", "/help"}:
            await self.telegram.send_message(
                chat_id,
                "<b>TransferThat</b>\n\n"
                "Send me text and I will create a temporary share.\n"
                "Send one of our share links or a numeric code to retrieve its text.\n\n"
                f"Shares expire automatically after "
                f"{self._format_remaining(self.settings.share_ttl_seconds)}.",
            )
            return

        share_token = extract_share_token(
            content,
            self.settings.public_base_url,
        )

        if share_token:
            await self._delete_incoming_message(
                chat_id,
                message.get("message_id"),
            )

            await self._retrieve_by_token(
                chat_id,
                share_token,
            )
            return

        if CODE_INPUT_PATTERN.fullmatch(content):
            await self._delete_incoming_message(
                chat_id,
                message.get("message_id"),
            )

            await self._retrieve_by_code(
                chat_id,
                content,
            )
            return

        if len(message_text) > self.settings.max_text_length:
            await self.telegram.send_message(
                chat_id,
                f"That text is too long. The limit is "
                f"{self.settings.max_text_length:,} characters.",
            )
            return

        user_key = fingerprint(
            f"telegram:{chat_id}",
            self.settings.app_secret,
        )

        allowed = await self.store.allow_request(
            f"tt:{{limits}}:telegram:create:{user_key}",
            self.settings.telegram_create_window,
            self.settings.telegram_create_limit,
        )

        if not allowed:
            await self.telegram.send_message(
                chat_id,
                "You have created several shares recently. Please try again later.",
            )
            return

        try:
            share = await self.shares.create_share(message_text)

        except Exception:
            logger.exception(
                "Telegram share creation failed."
            )

            await self.telegram.send_message(
                chat_id,
                "I couldn't create that share right now. Please try again shortly.",
            )
            return

        share_url = (
            f"{self.settings.public_base_url}/s/{share['token']}"
        )

        response_text = (
            "✅ <b>Share created</b>\n\n"
            f"🔗 <a href=\"{html.escape(share_url, quote=True)}\">Open share</a>\n"
            f"🔢 Code: <code>{share['code']}</code>\n"
            f"⏳ Expires in "
            f"{self._format_remaining(self.settings.share_ttl_seconds)}."
        )

        await self.telegram.send_message(
            chat_id,
            response_text,
            reply_markup={
                "inline_keyboard": [[
                    {
                        "text": "Copy code",
                        "copy_text": {
                            "text": share["code"],
                        },
                    }
                ]],
            },
        )

    async def _delete_incoming_message(
        self,
        chat_id: int,
        message_id: Any,
    ) -> None:
        if not isinstance(message_id, int):
            return

        try:
            await self.telegram.delete_message(
                chat_id,
                message_id,
            )

        except TelegramError:
            # Retrieval should still work if Telegram refuses the delete request.
            logger.info(
                "Telegram could not delete a recognized retrieval message."
            )

    async def _retrieve_by_token(
        self,
        chat_id: int,
        token: str,
    ) -> None:
        if not await self._allow_retrieval(chat_id):
            await self.telegram.send_message(
                chat_id,
                "Too many retrieval attempts. Please wait a minute and try again.",
            )
            return

        share = await self.shares.get_by_token(token)

        await self._send_retrieved_share(
            chat_id,
            share,
        )

    async def _retrieve_by_code(
        self,
        chat_id: int,
        code: str,
    ) -> None:
        if not await self._allow_code_retrieval(chat_id):
            await self.telegram.send_message(
                chat_id,
                "Too many code attempts. Please wait a minute and try again.",
            )
            return

        share = await self.shares.get_by_code(code)

        await self._send_retrieved_share(
            chat_id,
            share,
        )

    async def _allow_code_retrieval(
        self,
        chat_id: int,
    ) -> bool:
        user_key = fingerprint(
            f"telegram:{chat_id}",
            self.settings.app_secret,
        )

        return await self.store.allow_request(
            f"tt:{{limits}}:telegram:code:{user_key}",
            self.settings.telegram_code_read_window,
            self.settings.telegram_code_read_limit,
        )

    async def _allow_retrieval(
        self,
        chat_id: int,
    ) -> bool:
        user_key = fingerprint(
            f"telegram:{chat_id}",
            self.settings.app_secret,
        )

        return await self.store.allow_request(
            f"tt:{{limits}}:telegram:read:{user_key}",
            self.settings.telegram_read_window,
            self.settings.telegram_read_limit,
        )

    async def _send_retrieved_share(
        self,
        chat_id: int,
        share: dict[str, Any] | None,
    ) -> None:
        if share is None:
            await self.telegram.send_message(
                chat_id,
                "That share is not available. It may have expired or the code/link may be incorrect.",
            )
            return

        remaining = max(
            0,
            int(share.get("expires_at", time.time())) - int(time.time()),
        )

        expiry_label = self._format_remaining(remaining)

        original_text = str(share.get("text", ""))

        escaped_text = html.escape(
            original_text,
            quote=False,
        )

        # Telegram measures message length in UTF-16 code units.
        # This avoids overflowing the limit with emoji-heavy messages.
        text_length = len(
            original_text.encode("utf-16-le")
        ) // 2

        if text_length <= 3500:
            response = (
                "<b>Shared text</b>\n\n"
                f"<pre>{escaped_text}</pre>\n\n"
                f"<i>Expires in {expiry_label}.</i>"
            )

            reply_markup = None

            if 1 <= len(original_text) <= 256:
                reply_markup = {
                    "inline_keyboard": [[
                        {
                            "text": "Copy text",
                            "copy_text": {
                                "text": original_text,
                            },
                        }
                    ]],
                }

            await self.telegram.send_message(
                chat_id,
                response,
                reply_markup=reply_markup,
            )
            return

        caption = (
            "<b>Shared text</b>\n"
            "The text is attached as a plain-text file.\n"
            f"<i>Expires in {expiry_label}.</i>"
        )

        filename = (
            f"shared-text-{share.get('code', 'transfer')}.txt"
        )

        await self.telegram.send_document(
            chat_id,
            filename,
            original_text,
            caption,
        )

    @staticmethod
    def _format_remaining(seconds: int) -> str:
        if seconds < 60:
            return "less than a minute"

        minutes = max(1, seconds // 60)

        if minutes < 60:
            return (
                f"{minutes} minute"
                f"{'s' if minutes != 1 else ''}"
            )

        hours = minutes // 60
        remainder = minutes % 60

        if remainder:
            return (
                f"{hours} hour"
                f"{'s' if hours != 1 else ''} "
                f"{remainder} min"
            )

        return (
            f"{hours} hour"
            f"{'s' if hours != 1 else ''}"
        )
