"""Route-level tests for file retrieval and direct download redirects."""

import logging
import os
import time
import unittest
from unittest.mock import patch

import httpx

from app.config import Settings
from app.main import create_app


TOKEN = "A" * 12
CODE = "5831"


class FakeStore:

    async def allow_request(self, key, window_seconds, maximum):
        return True

    async def get_expired_file_objects(self, now, limit=25):
        return []


class FakeShares:

    def __init__(self):
        self.record = {
            "type": "file",
            "token": TOKEN,
            "code": CODE,
            "object_key": "files/private-object",
            "filename": "report final.pdf",
            "file_size": 1024,
            "created_at": int(time.time()),
            "expires_at": int(time.time()) + 1800,
        }

    async def get_by_token(self, token):
        return self.record if token == TOKEN else None

    async def get_by_code(self, code):
        return self.record if code == CODE else None


class FakeFileStorage:

    def __init__(self):
        self.download_requests = []

    async def create_download_url(
        self,
        object_key,
        filename,
        expires_in=300,
    ):
        self.download_requests.append(
            (object_key, filename, expires_in)
        )
        return "https://project.example/storage/signed-file?token=temporary"


class FileRouteTests(unittest.IsolatedAsyncioTestCase):

    async def asyncSetUp(self):
        values = {
            "PUBLIC_BASE_URL": "https://transferthat.example",
            "APP_SECRET": "test-secret",
        }

        with patch.dict(os.environ, values, clear=True):
            settings = Settings.from_environment()

        self.application = create_app(settings)
        self.store = FakeStore()
        self.shares = FakeShares()
        self.file_storage = FakeFileStorage()

        self.application.state.store = self.store
        self.application.state.shares = self.shares
        self.application.state.file_storage = self.file_storage

        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.application),
            base_url="https://transferthat.example",
            follow_redirects=False,
        )

    async def asyncTearDown(self):
        await self.client.aclose()

    async def test_file_link_redirects_directly_to_signed_download(self):
        response = await self.client.get(f"/s/{TOKEN}")

        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            response.headers["location"],
            "https://project.example/storage/signed-file?token=temporary",
        )
        self.assertEqual(
            self.file_storage.download_requests,
            [("files/private-object", "report final.pdf", 300)],
        )
        self.assertEqual(response.headers["cache-control"], "no-store")

    def test_httpx_request_logs_do_not_emit_urls_at_info_level(self):
        self.assertEqual(
            logging.getLogger("httpx").getEffectiveLevel(),
            logging.WARNING,
        )
        self.assertEqual(
            logging.getLogger("httpcore").getEffectiveLevel(),
            logging.WARNING,
        )

    async def test_health_endpoint_accepts_get_and_head(self):
        get_response = await self.client.get("/health")
        head_response = await self.client.head("/health")

        self.assertEqual(get_response.status_code, 200)
        self.assertEqual(get_response.text, "ok")
        self.assertEqual(head_response.status_code, 200)

    async def test_root_accepts_monitoring_head_probe(self):
        response = await self.client.head("/")

        self.assertEqual(response.status_code, 200)

    async def test_code_retrieval_returns_original_file_share_link(self):
        response = await self.client.post(
            "/api/retrieve",
            json={"code": CODE},
        )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["type"], "file")
        self.assertEqual(
            payload["share_url"],
            f"https://transferthat.example/s/{TOKEN}",
        )
        self.assertEqual(payload["filename"], "report final.pdf")


if __name__ == "__main__":
    unittest.main()
