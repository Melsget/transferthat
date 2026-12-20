"""Telegram Bot API client and automatic message handling."""

from __future__ import annotations

import asyncio
import html
import logging
import mimetypes
import secrets
import time
from typing import Any
from urllib.parse import quote

import httpx

from app.config import Settings
from app.file_storage import (
    FileStorageError,
    SupabaseFileStorage,
    cleanup_expired_files,
    sanitize_filename,
)
from app.security import (
    CODE_INPUT_PATTERN,
    extract_share_token,
    fingerprint,
)
from app.sharing import ShareError, ShareService, TOKEN_PATTERN
from app.storage import RedisStore, StorageError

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

    async def download_file(
        self,
        file_id: str,
        maximum_size: int,
    ) -> bytes:
        file_info = await self.call("getFile", {"file_id": file_id})

        if not isinstance(file_info, dict):
            raise TelegramError("Telegram did not return file information.")

        file_path = file_info.get("file_path")
        if not isinstance(file_path, str) or not file_path:
            raise TelegramError("Telegram did not provide a download path.")

        declared_size = file_info.get("file_size")
        if isinstance(declared_size, int) and declared_size > maximum_size:
            raise TelegramError(
                f"The maximum file size is {maximum_size // (1024 * 1024)} MB."
            )

        content = bytearray()
        file_url = (
            f"https://api.telegram.org/file/bot"
            f"{self._base_url.rsplit('/bot', 1)[-1]}/"
            f"{quote(file_path, safe='/')}"
        )

        try:
            async with self._client.stream(
                "GET",
                file_url,
                timeout=httpx.Timeout(120.0, connect=10.0),
            ) as response:
                response.raise_for_status()

                async for chunk in response.aiter_bytes():
                    if len(content) + len(chunk) > maximum_size:
                        raise TelegramError(
                            f"The maximum file size is {maximum_size // (1024 * 1024)} MB."
                        )
                    content.extend(chunk)

        except TelegramError:
            raise
        except httpx.HTTPError:
            raise TelegramError("Telegram could not provide that file.") from None

        if not content:
            raise TelegramError("The Telegram file is empty.")

        return bytes(content)

    async def send_message(
        self,
        chat_id: int,
        text: str,
        reply_markup: dict[str, Any] | None = None,
        reply_to_message_id: int | None = None,
    ) -> None:
        payload = {
            "chat_id": chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }

        if reply_markup is not None:
            payload["reply_markup"] = reply_markup

        if reply_to_message_id is not None:
            payload["reply_parameters"] = {
                "message_id": reply_to_message_id,
                "allow_sending_without_reply": True,
            }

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

    async def answer_callback_query(
        self,
        callback_query_id: str,
        text: str | None = None,
    ) -> None:
        payload: dict[str, Any] = {
            "callback_query_id": callback_query_id,
        }
        if text:
            payload["text"] = text

        await self.call("answerCallbackQuery", payload)

    async def edit_message_text(
        self,
        chat_id: int,
        message_id: int,
        text: str,
        reply_markup: dict[str, Any] | None = None,
    ) -> None:
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "message_id": message_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup

        await self.call("editMessageText", payload)

    async def send_document(
        self,
        chat_id: int,
        filename: str,
        content: str | bytes,
        caption: str,
    ) -> None:
        is_text = isinstance(content, str)
        file_bytes = content.encode("utf-8") if is_text else content
        content_type = (
            "text/plain; charset=utf-8"
            if is_text
            else mimetypes.guess_type(filename)[0] or "application/octet-stream"
        )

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
                        file_bytes,
                        content_type,
                    )
                },
                timeout=httpx.Timeout(120.0, connect=10.0),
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
                "allowed_updates": ["message", "callback_query"],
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
        file_storage: SupabaseFileStorage | None = None,
    ) -> None:
        self.settings = settings
        self.store = store
        self.shares = shares
        self.telegram = telegram
        self.file_storage = file_storage
        self._active_downloads: dict[
            tuple[int, int],
            tuple[str, asyncio.Task[None]],
        ] = {}

    async def close(self) -> None:
        """Cancel active Telegram file deliveries during application shutdown."""
        tasks = [
            task
            for _, task in self._active_downloads.values()
        ]
        for task in tasks:
            task.cancel()

        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

        self._active_downloads.clear()

    @staticmethod
    def _progress_bar(percent: int) -> str:
        bounded_percent = max(0, min(100, percent))
        filled = bounded_percent // 5
        return f"{'▓' * filled}{'░' * (20 - filled)} {bounded_percent}%"

    @classmethod
    def _download_status(
        cls,
        filename: str,
        percent: int,
        detail: str,
    ) -> str:
        safe_filename = html.escape(filename, quote=False)
        return (
            f"<b>{detail}</b>\n"
            f"<code>{safe_filename}</code>\n\n"
            f"<code>{cls._progress_bar(percent)}</code>"
        )

    @staticmethod
    def _cancel_keyboard(token: str) -> dict[str, Any]:
        return {
            "inline_keyboard": [[
                {
                    "text": "✖ Cancel",
                    "callback_data": f"cancel_file:{token}",
                }
            ]]
        }

    @staticmethod
    def _remove_keyboard() -> dict[str, Any]:
        return {"inline_keyboard": []}

    async def _safe_edit_download_status(
        self,
        chat_id: int,
        message_id: int,
        text: str,
        reply_markup: dict[str, Any] | None = None,
    ) -> None:
        try:
            await self.telegram.edit_message_text(
                chat_id,
                message_id,
                text,
                reply_markup=reply_markup,
            )
        except TelegramError:
            logger.warning("Telegram download status message could not be updated.")

    async def _handle_callback_query(
        self,
        callback_query: dict[str, Any],
    ) -> None:
        callback_id = callback_query.get("id")
        data = callback_query.get("data")
        message = callback_query.get("message")
        user = callback_query.get("from")

        if not isinstance(callback_id, str):
            return

        if not isinstance(message, dict) or not isinstance(user, dict):
            await self.telegram.answer_callback_query(
                callback_id,
                "This action is only available in your private chat.",
            )
            return

        chat = message.get("chat")
        chat_id = chat.get("id") if isinstance(chat, dict) else None
        message_id = message.get("message_id")

        if (
            not isinstance(chat, dict)
            or chat.get("type") != "private"
            or not isinstance(chat_id, int)
            or not isinstance(message_id, int)
            or user.get("id") != chat_id
        ):
            await self.telegram.answer_callback_query(
                callback_id,
                "This action is only available in your private chat.",
            )
            return

        if isinstance(data, str) and data.startswith("download_file:"):
            await self._start_file_download(
                callback_id,
                chat_id,
                message_id,
                data.partition(":")[2],
            )
            return

        if isinstance(data, str) and data.startswith("cancel_file:"):
            await self._cancel_file_download(
                callback_id,
                chat_id,
                message_id,
                data.partition(":")[2],
            )
            return

        await self.telegram.answer_callback_query(
            callback_id,
            "This button is no longer available.",
        )

    async def _start_file_download(
        self,
        callback_id: str,
        chat_id: int,
        message_id: int,
        token: str,
    ) -> None:
        await self.telegram.answer_callback_query(
            callback_id,
            "Preparing your download…",
        )

        if not TOKEN_PATTERN.fullmatch(token):
            await self._safe_edit_download_status(
                chat_id,
                message_id,
                "This file share is not available.",
                self._remove_keyboard(),
            )
            return

        key = (chat_id, message_id)
        active = self._active_downloads.get(key)
        if active is not None and not active[1].done():
            return

        if self.file_storage is None:
            await self._safe_edit_download_status(
                chat_id,
                message_id,
                "File downloads are temporarily unavailable.",
                self._remove_keyboard(),
            )
            return

        if not await self._allow_retrieval(chat_id):
            await self._safe_edit_download_status(
                chat_id,
                message_id,
                "Too many download attempts. Please wait a minute and try again.",
                self._remove_keyboard(),
            )
            return

        try:
            share = await self.shares.get_by_token(token)
        except StorageError:
            logger.exception("Telegram file download lookup failed.")
            await self._safe_edit_download_status(
                chat_id,
                message_id,
                "The file share could not be checked. Please try again.",
                self._remove_keyboard(),
            )
            return

        if (
            share is None
            or share.get("type") != "file"
            or int(share.get("expires_at", 0)) <= int(time.time())
        ):
            await self._safe_edit_download_status(
                chat_id,
                message_id,
                "This file share has expired or is unavailable.",
                self._remove_keyboard(),
            )
            return

        object_key = share.get("object_key")
        file_size = share.get("file_size")
        if (
            not isinstance(object_key, str)
            or not object_key.startswith("files/")
            or not isinstance(file_size, int)
            or file_size <= 0
            or file_size > self.settings.max_file_size_bytes
        ):
            await self._safe_edit_download_status(
                chat_id,
                message_id,
                "The stored file details are invalid.",
                self._remove_keyboard(),
            )
            return

        allowed = await self.store.allow_request(
            "tt:{limits}:file-downloads:monthly",
            30 * 86400,
            self.settings.file_download_monthly_limit,
        )
        if not allowed:
            await self._safe_edit_download_status(
                chat_id,
                message_id,
                "The file download limit has been reached. Please try again later.",
                self._remove_keyboard(),
            )
            return

        filename = sanitize_filename(share.get("filename"))
        await self.telegram.edit_message_text(
            chat_id,
            message_id,
            self._download_status(filename, 0, "Preparing your file…"),
            reply_markup=self._cancel_keyboard(token),
        )

        task = asyncio.create_task(
            self._deliver_file_to_telegram(
                key,
                chat_id,
                message_id,
                token,
                object_key,
                filename,
                file_size,
            )
        )
        self._active_downloads[key] = (token, task)

    async def _cancel_file_download(
        self,
        callback_id: str,
        chat_id: int,
        message_id: int,
        token: str,
    ) -> None:
        await self.telegram.answer_callback_query(
            callback_id,
            "Cancelling download…",
        )

        active = self._active_downloads.get((chat_id, message_id))
        if active is None or active[0] != token:
            return

        task = active[1]
        if task.done():
            return

        task.cancel()
        await self._safe_edit_download_status(
            chat_id,
            message_id,
            "✖ <b>Download cancelled.</b>",
            self._remove_keyboard(),
        )

    async def _deliver_file_to_telegram(
        self,
        key: tuple[int, int],
        chat_id: int,
        message_id: int,
        token: str,
        object_key: str,
        filename: str,
        expected_size: int,
    ) -> None:
        current_task = asyncio.current_task()
        last_percent = 0

        async def report_progress(received: int, total: int | None) -> None:
            nonlocal last_percent
            denominator = total or expected_size
            if denominator <= 0:
                return

            percent = min(80, int(received * 80 / denominator))
            percent = (percent // 10) * 10
            if percent <= last_percent:
                return

            last_percent = percent
            await self._safe_edit_download_status(
                chat_id,
                message_id,
                self._download_status(
                    filename,
                    percent,
                    "Downloading your file…",
                ),
                reply_markup=self._cancel_keyboard(token),
            )

        try:
            if self.file_storage is None:
                raise FileStorageError("File storage is unavailable.")

            content = await self.file_storage.download_object(
                object_key,
                self.settings.max_file_size_bytes,
                progress_callback=report_progress,
            )
            if len(content) != expected_size:
                raise FileStorageError(
                    "The stored file size does not match its share record."
                )

            await self._safe_edit_download_status(
                chat_id,
                message_id,
                self._download_status(
                    filename,
                    90,
                    "Sending file to Telegram…",
                ),
                reply_markup=self._cancel_keyboard(token),
            )

            await self.telegram.send_document(
                chat_id,
                filename,
                content,
                "<b>Transferred with TransferThat</b>",
            )

            # Once Telegram accepts the document, a late Cancel click must not
            # overwrite a successful delivery with a cancelled status.
            active = self._active_downloads.get(key)
            if active is not None and active[1] is current_task:
                self._active_downloads.pop(key, None)

            await self._safe_edit_download_status(
                chat_id,
                message_id,
                self._download_status(
                    filename,
                    100,
                    "✅ Download complete",
                ),
                self._remove_keyboard(),
            )

        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Telegram file delivery failed.")
            await self._safe_edit_download_status(
                chat_id,
                message_id,
                "The file could not be delivered. Please try again.",
                self._remove_keyboard(),
            )
        finally:
            active = self._active_downloads.get(key)
            if active is not None and active[1] is current_task:
                self._active_downloads.pop(key, None)

    @staticmethod
    def _get_file_attachment(message: dict[str, Any]) -> dict[str, Any] | None:
        supported = {
            "document": "shared-file",
            "video": "shared-video.mp4",
            "audio": "shared-audio.bin",
            "animation": "shared-animation.mp4",
            "voice": "shared-voice.ogg",
            "video_note": "shared-video-note.mp4",
        }

        for media_type, fallback_name in supported.items():
            media = message.get(media_type)
            if isinstance(media, dict) and media.get("file_id"):
                return {
                    "file_id": media["file_id"],
                    "filename": media.get("file_name") or fallback_name,
                    "file_size": media.get("file_size"),
                }

        photos = message.get("photo")
        if isinstance(photos, list) and photos:
            photo = max(
                (item for item in photos if isinstance(item, dict)),
                key=lambda item: (
                    int(item.get("file_size", 0)),
                    int(item.get("width", 0)) * int(item.get("height", 0)),
                ),
                default=None,
            )
            if photo and photo.get("file_id"):
                return {
                    "file_id": photo["file_id"],
                    "filename": "shared-photo.jpg",
                    "file_size": photo.get("file_size"),
                }

        return None

    async def _create_file_share(
        self,
        chat_id: int,
        attachment: dict[str, Any],
        reply_to_message_id: int | None = None,
    ) -> None:
        if self.file_storage is None:
            await self.telegram.send_message(
                chat_id,
                "File sharing is not available right now. Please send text instead.",
            )
            return

        declared_size = attachment.get("file_size")
        if (
            isinstance(declared_size, int)
            and declared_size > self.settings.max_file_size_bytes
        ):
            await self.telegram.send_message(
                chat_id,
                f"The file limit is {self.settings.max_file_size_bytes // (1024 * 1024)} MB.",
            )
            return

        await cleanup_expired_files(self.store, self.file_storage)

        user_key = fingerprint(
            f"telegram:{chat_id}",
            self.settings.app_secret,
        )
        allowed = await self.store.allow_request(
            f"tt:{{limits}}:telegram:file-create:{user_key}",
            self.settings.telegram_create_window,
            self.settings.telegram_create_limit,
        )
        if not allowed:
            await self.telegram.send_message(
                chat_id,
                "You have shared several files recently. Please try again later.",
            )
            return

        daily_allowed = await self.store.allow_request(
            "tt:{limits}:file-uploads:daily",
            86400,
            self.settings.file_upload_daily_limit,
        )
        if not daily_allowed:
            await self.telegram.send_message(
                chat_id,
                "The daily file-sharing limit has been reached. Please try again tomorrow.",
            )
            return

        object_key = f"files/{secrets.token_urlsafe(24)}"
        uploaded = False
        expiry_tracked = False

        try:
            content = await self.telegram.download_file(
                attachment["file_id"],
                self.settings.max_file_size_bytes,
            )
            filename = sanitize_filename(attachment.get("filename"))

            await self.file_storage.upload_object(
                object_key,
                content,
            )
            uploaded = True

            await self.store.track_file_expiry(
                object_key,
                int(time.time()) + self.settings.share_ttl_seconds + 10,
            )
            expiry_tracked = True

            share = await self.shares.create_file_share(
                object_key=object_key,
                filename=filename,
                file_size=len(content),
            )

        except TelegramError as exc:
            await self.telegram.send_message(
                chat_id,
                str(exc),
            )
            return

        except (FileStorageError, ShareError, StorageError):
            logger.exception("Telegram file share creation failed.")

            if uploaded:
                if not expiry_tracked:
                    try:
                        await self.store.track_file_expiry(
                            object_key,
                            int(time.time()) + self.settings.share_ttl_seconds + 10,
                        )
                        expiry_tracked = True
                    except StorageError:
                        logger.exception(
                            "Telegram file could not be added to the expiry queue."
                        )

                try:
                    await self.file_storage.delete_object(object_key)
                except FileStorageError:
                    logger.exception(
                        "Telegram file cleanup failed; its expiry entry is retained."
                    )
                else:
                    if expiry_tracked:
                        try:
                            await self.store.remove_file_expiry(object_key)
                        except StorageError:
                            logger.exception(
                                "Deleted Telegram file expiry entry could not be removed."
                            )

            await self.telegram.send_message(
                chat_id,
                "I couldn't create that file share right now. Please try again shortly.",
            )
            return

        share_url = (
            f"{self.settings.public_base_url}/s/{share['token']}"
        )
        size_label = (
            f"{len(content) / (1024 * 1024):.1f} MB"
            if len(content) >= 1024 * 1024
            else f"{max(1, len(content) // 1024)} KB"
        )
        response_text = (
            "✅ <b>File share created</b>\n\n"
            f"<code>{html.escape(filename, quote=False)}</code> · {size_label}\n"
            f"🔗 <a href=\"{html.escape(share_url, quote=True)}\">Open download link</a>\n"
            f"🔢 Code: <code>{share['code']}</code>\n"
            f"⏳ Expires in {self._format_remaining(self.settings.share_ttl_seconds)}."
        )
        await self.telegram.send_message(
            chat_id,
            response_text,
            reply_markup={
                "inline_keyboard": [[
                    {
                        "text": "Copy link",
                        "copy_text": {"text": share_url},
                    }
                ]]
            },
            reply_to_message_id=reply_to_message_id,
        )

    async def handle_update(
        self,
        update: dict[str, Any],
    ) -> None:
        callback_query = update.get("callback_query")
        if isinstance(callback_query, dict):
            await self._handle_callback_query(callback_query)
            return

        message = update.get("message")

        if not isinstance(message, dict):
            return

        chat = message.get("chat") or {}
        chat_id = chat.get("id")

        if not isinstance(chat_id, int):
            return

        if chat.get("type") != "private":
            return

        attachment = self._get_file_attachment(message)
        if attachment is not None:
            await self._create_file_share(
                chat_id,
                attachment,
                reply_to_message_id=message.get("message_id"),
            )
            return

        message_text = message.get("text") or message.get("caption")

        if not isinstance(message_text, str) or not message_text.strip():
            await self.telegram.send_message(
                chat_id,
                "Send text, a file, or one of our share links or numeric codes to transfer content.",
            )
            return

        content = message_text.strip()

        if content in {"/start", "/help"}:
            await self.telegram.send_message(
                chat_id,
                "<b>TransferThat</b>\n"
                "Move content between Telegram and your other devices.\n\n"
                "<b>Send to create a share</b>\n"
                "Text, links, files, photos, videos, audio or voice messages.\n\n"
                "<b>Send to retrieve a share</b>\n"
                "A TransferThat link or numeric code.\n\n"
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
                        "text": "Copy link",
                        "copy_text": {
                            "text": share_url,
                        },
                    }
                ]],
            },
            reply_to_message_id=message.get("message_id"),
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

        if share.get("type") == "file":
            share_url = (
                f"{self.settings.public_base_url}/s/{share['token']}"
            )
            filename = html.escape(
                str(share.get("filename", "shared-file")),
                quote=False,
            )
            file_size = int(share.get("file_size", 0))
            size_label = (
                f"{file_size / (1024 * 1024):.1f} MB"
                if file_size >= 1024 * 1024
                else f"{max(1, file_size // 1024)} KB"
            )
            await self.telegram.send_message(
                chat_id,
                "<b>Shared file</b>\n\n"
                f"<code>{filename}</code>\n"
                f"<i>{size_label} · Temporary share</i>",
                reply_markup={
                    "inline_keyboard": [[
                        {
                            "text": "⬇️ Download to Telegram",
                            "callback_data": f"download_file:{share['token']}",
                        }
                    ]]
                },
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
