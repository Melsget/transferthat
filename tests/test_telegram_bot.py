"""Tests for automatic Telegram message recognition and responses."""

import os
import time
import unittest

from unittest.mock import patch

from app.config import Settings
from app.telegram_bot import TelegramError, TelegramHandler


TOKEN = "A" * 32
CODE = "5831"


def make_settings():
    values = {
        "PUBLIC_BASE_URL": "https://transferthat.example",
        "APP_SECRET": "test-secret",
        "TELEGRAM_BOT_TOKEN": "test-token",
        "TELEGRAM_WEBHOOK_SECRET": "test-webhook-secret",
        "CODE_LENGTH": "4",
        "SHARE_TTL_SECONDS": "3600",
        "MAX_TEXT_LENGTH": "20000",
    }

    with patch.dict(os.environ, values, clear=True):
        return Settings.from_environment()


class FakeStore:

    async def allow_request(self, key, window_seconds, maximum):
        return True


class FakeShares:

    def __init__(self):
        self.created_texts = []

        self.by_code = {
            CODE: {
                "token": TOKEN,
                "code": CODE,
                "text": "Original shared text.",
                "created_at": int(time.time()),
                "expires_at": int(time.time()) + 1800,
            }
        }

        self.by_token = {
            TOKEN: self.by_code[CODE]
        }

    async def create_share(self, text):
        self.created_texts.append(text)

        record = {
            "token": TOKEN,
            "code": CODE,
            "text": text,
            "created_at": int(time.time()),
            "expires_at": int(time.time()) + 3600,
        }

        self.by_code[CODE] = record
        self.by_token[TOKEN] = record

        return record

    async def get_by_code(self, code):
        return self.by_code.get(code)

    async def get_by_token(self, token):
        return self.by_token.get(token)


class FakeTelegram:

    def __init__(self, delete_fails=False):
        self.events = []
        self.delete_fails = delete_fails

    async def delete_message(self, chat_id, message_id):
        self.events.append(
            ("delete", chat_id, message_id)
        )

        if self.delete_fails:
            raise TelegramError("Simulated deletion failure")

    async def send_message(self, chat_id, text, reply_markup=None):
        self.events.append(
            ("message", chat_id, text, reply_markup)
        )

    async def send_document(
        self,
        chat_id,
        filename,
        content,
        caption,
    ):
        self.events.append(
            ("document", chat_id, filename, content, caption)
        )


class TelegramHandlerTests(unittest.IsolatedAsyncioTestCase):

    def setUp(self):
        self.settings = make_settings()
        self.store = FakeStore()
        self.shares = FakeShares()
        self.telegram = FakeTelegram()

        self.handler = TelegramHandler(
            self.settings,
            self.store,
            self.shares,
            self.telegram,
        )

    def make_update(self, text, message_id=10):
        return {
            "update_id": 1000,
            "message": {
                "message_id": message_id,
                "chat": {
                    "id": 12345,
                    "type": "private",
                },
                "text": text,
            },
        }

    async def test_normal_text_creates_share(self):
        await self.handler.handle_update(
            self.make_update("Hello from Telegram")
        )

        self.assertEqual(
            self.shares.created_texts,
            ["Hello from Telegram"],
        )

        self.assertEqual(
            self.telegram.events[-1][0],
            "message",
        )

        self.assertIn(
            "Share created",
            self.telegram.events[-1][2],
        )

    async def test_created_share_includes_copy_code_button(self):
        await self.handler.handle_update(
            self.make_update("Copy button test")
        )

        reply_markup = self.telegram.events[-1][3]
        button = reply_markup["inline_keyboard"][0][0]

        self.assertEqual(button["text"], "Copy code")
        self.assertEqual(button["copy_text"]["text"], CODE)

    async def test_external_url_creates_share(self):
        await self.handler.handle_update(
            self.make_update("https://google.com")
        )

        self.assertEqual(
            self.shares.created_texts,
            ["https://google.com"],
        )

    async def test_number_inside_sentence_creates_share(self):
        text = "My number is 12345678"

        await self.handler.handle_update(
            self.make_update(text)
        )

        self.assertEqual(
            self.shares.created_texts,
            [text],
        )

    async def test_group_messages_are_ignored_silently(self):
        update = self.make_update("scheduled keep-alive message")
        update["message"]["chat"]["type"] = "supergroup"

        await self.handler.handle_update(update)

        self.assertEqual(self.telegram.events, [])
        self.assertEqual(self.shares.created_texts, [])

    async def test_standalone_code_retrieves_share(self):
        await self.handler.handle_update(
            self.make_update(CODE)
        )

        self.assertEqual(
            [event[0] for event in self.telegram.events],
            ["delete", "message"],
        )

        self.assertIn(
            "Original shared text.",
            self.telegram.events[-1][2],
        )

    async def test_short_retrieved_text_includes_copy_button(self):
        await self.handler.handle_update(
            self.make_update(CODE)
        )

        button = self.telegram.events[-1][3]["inline_keyboard"][0][0]

        self.assertEqual(button["text"], "Copy text")
        self.assertEqual(
            button["copy_text"]["text"],
            "Original shared text.",
        )

    async def test_retrieved_text_over_256_characters_has_no_copy_button(self):
        self.shares.by_code[CODE]["text"] = "x" * 257

        await self.handler.handle_update(
            self.make_update(CODE)
        )

        self.assertIsNone(self.telegram.events[-1][3])

    async def test_code_message_is_deleted_before_response(self):
        await self.handler.handle_update(
            self.make_update(CODE, message_id=25)
        )

        self.assertEqual(
            self.telegram.events[0],
            ("delete", 12345, 25),
        )

    async def test_own_share_link_retrieves_content(self):
        url = (
            f"{self.settings.public_base_url}/s/{TOKEN}"
        )

        await self.handler.handle_update(
            self.make_update(url)
        )

        self.assertEqual(
            [event[0] for event in self.telegram.events],
            ["delete", "message"],
        )

        self.assertIn(
            "Original shared text.",
            self.telegram.events[-1][2],
        )

    async def test_message_is_not_lost_when_deletion_fails(self):
        self.telegram.delete_fails = True

        await self.handler.handle_update(
            self.make_update(CODE)
        )

        self.assertEqual(
            [event[0] for event in self.telegram.events],
            ["delete", "message"],
        )

        self.assertIn(
            "Original shared text.",
            self.telegram.events[-1][2],
        )

    async def test_missing_share_returns_unavailable_message(self):
        self.shares.by_code.pop(CODE)

        await self.handler.handle_update(
            self.make_update(CODE)
        )

        self.assertIn(
            "not available",
            self.telegram.events[-1][2].lower(),
        )

    async def test_long_unicode_share_uses_text_document(self):
        long_text = "😀" * 1800

        self.shares.by_code[CODE]["text"] = long_text

        await self.handler.handle_update(
            self.make_update(CODE)
        )

        self.assertEqual(
            self.telegram.events[-1][0],
            "document",
        )

        self.assertEqual(
            self.telegram.events[-1][3],
            long_text,
        )

    async def test_start_command_returns_help(self):
        await self.handler.handle_update(
            self.make_update("/start")
        )

        self.assertEqual(
            len(self.telegram.events),
            1,
        )

        self.assertIn(
            "TransferThat",
            self.telegram.events[0][2],
        )

    async def test_forwarded_caption_can_create_share(self):
        update = {
            "update_id": 1001,
            "message": {
                "message_id": 11,
                "chat": {
                    "id": 12345,
                    "type": "private",
                },
                "caption": "Forwarded message caption",
            },
        }

        await self.handler.handle_update(update)

        self.assertEqual(
            self.shares.created_texts,
            ["Forwarded message caption"],
        )


if __name__ == "__main__":
    unittest.main()
