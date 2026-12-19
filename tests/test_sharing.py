"""Tests for temporary share creation, retrieval and validation."""

import json
import os
import re
import time
import unittest

from unittest.mock import patch

from app.config import Settings
from app.security import extract_share_token, fingerprint
from app.sharing import ShareError, ShareService


class FakeStore:
    """In-memory store for isolated sharing tests."""

    def __init__(self):
        self.shares = {}
        self.codes = {}

    async def create_share(self, token, code, payload, ttl):
        if token in self.shares or code in self.codes:
            return False

        record = json.loads(payload)

        self.shares[token] = record
        self.codes[code] = token

        return True

    async def get_by_token(self, token):
        return self.shares.get(token)

    async def get_by_code(self, code):
        token = self.codes.get(code)
        return self.shares.get(token) if token else None


def make_settings(**overrides):
    values = {
        "PUBLIC_BASE_URL": "https://transferthat.example",
        "APP_SECRET": "test-secret",
        "CODE_LENGTH": "4",
        "SHARE_TTL_SECONDS": "3600",
        "MAX_TEXT_LENGTH": "100",
    }

    values.update(overrides)

    with patch.dict(os.environ, values, clear=True):
        return Settings.from_environment()


class SharingTests(unittest.IsolatedAsyncioTestCase):

    def setUp(self):
        self.settings = make_settings()
        self.store = FakeStore()
        self.shares = ShareService(self.store, self.settings)

    async def test_create_share_generates_valid_identifiers(self):
        share = await self.shares.create_share(
            "Hello from TransferThat."
        )

        self.assertTrue(
            re.fullmatch(r"[A-Za-z0-9_-]{12}", share["token"])
        )

        self.assertTrue(
            re.fullmatch(r"\d{4}", share["code"])
        )

        self.assertEqual(
            share["text"],
            "Hello from TransferThat.",
        )

    async def test_share_uses_configured_expiration(self):
        before = int(time.time())

        share = await self.shares.create_share("Temporary text")

        self.assertGreaterEqual(share["created_at"], before)

        self.assertEqual(
            share["expires_at"] - share["created_at"],
            3600,
        )

    async def test_legacy_32_character_tokens_remain_retrievable(self):
        legacy_token = "A" * 32
        self.store.shares[legacy_token] = {
            "token": legacy_token,
            "text": "Legacy share",
        }

        retrieved = await self.shares.get_by_token(legacy_token)

        self.assertEqual(retrieved["text"], "Legacy share")

    async def test_custom_code_length_is_respected(self):
        settings = make_settings(CODE_LENGTH="6")

        service = ShareService(FakeStore(), settings)

        share = await service.create_share("Custom code test")

        self.assertTrue(
            re.fullmatch(r"\d{6}", share["code"])
        )

    async def test_create_file_share_stores_object_metadata(self):
        share = await self.shares.create_file_share(
            object_key="files/random-object-key",
            filename="notes.pdf",
            file_size=2048,
        )

        self.assertEqual(share["type"], "file")
        self.assertEqual(share["object_key"], "files/random-object-key")
        self.assertEqual(share["filename"], "notes.pdf")
        self.assertEqual(share["file_size"], 2048)
        self.assertEqual(
            await self.shares.get_by_token(share["token"]),
            share,
        )

    async def test_invalid_file_share_metadata_is_rejected(self):
        with self.assertRaises(ShareError):
            await self.shares.create_file_share(
                object_key="../outside/file",
                filename="file.pdf",
                file_size=10,
            )

    async def test_share_can_be_retrieved_by_token(self):
        created = await self.shares.create_share("Token retrieval")

        retrieved = await self.shares.get_by_token(
            created["token"]
        )

        self.assertEqual(retrieved["text"], "Token retrieval")

    async def test_share_can_be_retrieved_by_code(self):
        created = await self.shares.create_share("Code retrieval")

        retrieved = await self.shares.get_by_code(
            created["code"]
        )

        self.assertEqual(retrieved["text"], "Code retrieval")

    async def test_both_identifiers_retrieve_same_record(self):
        created = await self.shares.create_share("Same record")

        by_token = await self.shares.get_by_token(
            created["token"]
        )

        by_code = await self.shares.get_by_code(
            created["code"]
        )

        self.assertEqual(by_token, by_code)

    async def test_empty_text_is_rejected(self):
        with self.assertRaises(ShareError):
            await self.shares.create_share("   ")

    async def test_oversized_text_is_rejected(self):
        with self.assertRaises(ShareError):
            await self.shares.create_share("x" * 101)

    async def test_invalid_token_is_rejected(self):
        result = await self.shares.get_by_token("invalid-token")
        self.assertIsNone(result)

    async def test_invalid_code_is_rejected(self):
        result = await self.shares.get_by_code("123")
        self.assertIsNone(result)

    async def test_missing_share_returns_none(self):
        result = await self.shares.get_by_code("12345678")
        self.assertIsNone(result)


class SecurityHelperTests(unittest.TestCase):

    def test_short_share_link_is_recognized(self):
        token = "A" * 12

        result = extract_share_token(
            f"https://transferthat.example/s/{token}",
            "https://transferthat.example",
        )

        self.assertEqual(result, token)

    def test_own_share_link_is_recognized(self):
        token = "A" * 32

        result = extract_share_token(
            f"https://transferthat.example/s/{token}",
            "https://transferthat.example",
        )

        self.assertEqual(result, token)

    def test_external_link_is_not_recognized(self):
        result = extract_share_token(
            "https://google.com",
            "https://transferthat.example",
        )

        self.assertIsNone(result)

    def test_text_around_our_link_is_not_recognized(self):
        token = "A" * 32

        result = extract_share_token(
            f"Please open https://transferthat.example/s/{token}",
            "https://transferthat.example",
        )

        self.assertIsNone(result)

    def test_fingerprint_is_deterministic(self):
        first = fingerprint("user-address", "test-secret")
        second = fingerprint("user-address", "test-secret")

        self.assertEqual(first, second)

    def test_fingerprint_does_not_expose_original_value(self):
        result = fingerprint("private-value", "test-secret")

        self.assertNotIn("private-value", result)


if __name__ == "__main__":
    unittest.main()
