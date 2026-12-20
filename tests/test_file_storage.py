"""Tests for private Supabase Storage uploads, signed downloads and cleanup."""

import asyncio
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import httpx

from app.file_storage import (
    FileStorageError,
    SupabaseFileStorage,
    cleanup_expired_files,
    sanitize_filename,
)



class SupabaseSettingsTests(unittest.TestCase):

    def test_new_secret_key_enables_private_file_storage(self):
        from app.config import Settings

        values = {
            "PUBLIC_BASE_URL": "https://transferthat.example",
            "SUPABASE_URL": "https://project.example",
            "SUPABASE_SECRET_KEY": "sb_secret_test",
            "SUPABASE_STORAGE_BUCKET": "transferthat-files",
        }

        with patch.dict("os.environ", values, clear=True):
            settings = Settings.from_environment()

        self.assertTrue(settings.file_storage_is_configured)
        self.assertEqual(settings.supabase_secret_key, "sb_secret_test")

    def test_legacy_service_role_key_remains_supported(self):
        from app.config import Settings

        values = {
            "PUBLIC_BASE_URL": "https://transferthat.example",
            "SUPABASE_URL": "https://project.example",
            "SUPABASE_SERVICE_ROLE_KEY": "legacy-service-role-jwt",
            "SUPABASE_STORAGE_BUCKET": "transferthat-files",
        }

        with patch.dict("os.environ", values, clear=True):
            settings = Settings.from_environment()

        self.assertTrue(settings.file_storage_is_configured)
        self.assertEqual(
            settings.supabase_secret_key,
            "legacy-service-role-jwt",
        )

    def test_scheme_less_project_host_is_normalized(self):
        from app.config import Settings

        values = {
            "PUBLIC_BASE_URL": "https://transferthat.example",
            "SUPABASE_URL": "project.supabase.co",
            "SUPABASE_SECRET_KEY": "sb_secret_test",
        }

        with patch.dict("os.environ", values, clear=True):
            settings = Settings.from_environment()

        self.assertEqual(
            settings.supabase_url,
            "https://project.supabase.co",
        )
        self.assertTrue(settings.file_storage_is_configured)

    def test_project_reference_is_normalized_to_project_url(self):
        from app.config import Settings

        values = {
            "PUBLIC_BASE_URL": "https://transferthat.example",
            "SUPABASE_URL": "abcdefghijklmnopqrst",
            "SUPABASE_SECRET_KEY": "sb_secret_test",
        }

        with patch.dict("os.environ", values, clear=True):
            settings = Settings.from_environment()

        self.assertEqual(
            settings.supabase_url,
            "https://abcdefghijklmnopqrst.supabase.co",
        )
        self.assertTrue(settings.file_storage_is_configured)

    def test_environment_assignment_line_is_accepted(self):
        from app.config import Settings

        values = {
            "PUBLIC_BASE_URL": "https://transferthat.example",
            "SUPABASE_URL": "SUPABASE_URL=https://project.supabase.co",
            "SUPABASE_SECRET_KEY": "sb_secret_test",
        }

        with patch.dict("os.environ", values, clear=True):
            settings = Settings.from_environment()

        self.assertEqual(
            settings.supabase_url,
            "https://project.supabase.co",
        )
        self.assertTrue(settings.file_storage_is_configured)

    def test_invalid_supabase_url_disables_file_storage(self):
        from app.config import Settings

        values = {
            "PUBLIC_BASE_URL": "https://transferthat.example",
            "SUPABASE_URL": "https://project.supabase.co/dashboard/project",
            "SUPABASE_SECRET_KEY": "sb_secret_test",
        }

        with patch.dict("os.environ", values, clear=True):
            settings = Settings.from_environment()

        self.assertFalse(settings.supabase_url_is_valid)
        self.assertFalse(settings.file_storage_is_configured)


class SupabaseFileStorageTests(unittest.TestCase):

    def test_invalid_project_url_is_rejected_before_requests(self):
        with self.assertRaisesRegex(ValueError, "SUPABASE_URL"):
            SupabaseFileStorage(
                "project-ref",
                "test-secret",
                "transferthat-files",
            )

    def test_filename_removes_paths_and_control_characters(self):
        self.assertEqual(
            sanitize_filename("../../folder\\report.pdf"),
            "report.pdf",
        )
        self.assertEqual(
            sanitize_filename(" bad\r\nname.txt "),
            "badname.txt",
        )
        self.assertEqual(
            sanitize_filename("..."),
            "shared-file",
        )

    def test_upload_signed_download_and_delete_use_private_bucket(self):
        requests = []

        def handle_request(request):
            requests.append(request)

            if "/object/sign/" in request.url.path:
                return httpx.Response(
                    200,
                    json={
                        "signedURL": (
                            "/object/sign/transferthat-files/files/opaque"
                            "?token=signed-token"
                        )
                    },
                )

            return httpx.Response(200, json={"message": "ok"})

        async def run():
            client = httpx.AsyncClient(
                transport=httpx.MockTransport(handle_request)
            )
            storage = SupabaseFileStorage(
                "https://project.example",
                "service-role-test-key",
                "transferthat-files",
                client=client,
            )

            await storage.upload_object(
                "files/random-object",
                b"file bytes",
            )
            signed_url = await storage.create_download_url(
                "files/random-object",
                "report final.pdf",
                expires_in=300,
            )
            await storage.delete_object("files/random-object")
            await storage.close()

            return signed_url

        signed_url = asyncio.run(run())

        self.assertEqual(len(requests), 3)

        upload = requests[0]
        self.assertEqual(upload.method, "POST")
        self.assertEqual(
            upload.url.path,
            "/storage/v1/object/transferthat-files/files/random-object",
        )
        self.assertEqual(upload.content, b"file bytes")
        self.assertEqual(
            upload.headers["authorization"],
            "Bearer service-role-test-key",
        )
        self.assertEqual(
            upload.headers["apikey"],
            "service-role-test-key",
        )

        signed_request = requests[1]
        self.assertEqual(signed_request.method, "POST")
        self.assertEqual(
            signed_request.url.path,
            "/storage/v1/object/sign/transferthat-files/files/random-object",
        )
        self.assertEqual(signed_request.read(), b'{"expiresIn":300}')

        query = parse_qs(urlsplit(signed_url).query)
        self.assertEqual(query["token"], ["signed-token"])
        self.assertEqual(query["download"], ["report final.pdf"])

        delete = requests[2]
        self.assertEqual(delete.method, "DELETE")
        self.assertEqual(
            delete.url.path,
            "/storage/v1/object/transferthat-files",
        )
        self.assertEqual(
            delete.read(),
            b'{"prefixes":["files/random-object"]}',
        )

    def test_new_supabase_secret_key_is_not_sent_as_bearer_jwt(self):
        requests = []

        def handle_request(request):
            requests.append(request)
            return httpx.Response(200, json={"message": "ok"})

        async def run():
            client = httpx.AsyncClient(
                transport=httpx.MockTransport(handle_request)
            )
            storage = SupabaseFileStorage(
                "https://project.example",
                "sb_secret_test-key",
                "transferthat-files",
                client=client,
            )
            await storage.upload_object(
                "files/secret-key-object",
                b"file bytes",
            )
            await storage.close()

        asyncio.run(run())

        self.assertEqual(len(requests), 1)
        self.assertEqual(
            requests[0].headers["apikey"],
            "sb_secret_test-key",
        )
        self.assertNotIn(
            "authorization",
            requests[0].headers,
        )

    def test_private_download_returns_bytes_and_reports_progress(self):
        requests = []
        progress = []

        def handle_request(request):
            requests.append(request)
            content = b"private file content"
            return httpx.Response(
                200,
                content=content,
                headers={"content-length": str(len(content))},
            )

        async def run():
            client = httpx.AsyncClient(
                transport=httpx.MockTransport(handle_request)
            )
            storage = SupabaseFileStorage(
                "https://project.example",
                "sb_secret_test-key",
                "transferthat-files",
                client=client,
            )

            async def on_progress(received, total):
                progress.append((received, total))

            content = await storage.download_object(
                "files/private-file",
                1024,
                progress_callback=on_progress,
            )
            await storage.close()
            return content

        content = asyncio.run(run())

        self.assertEqual(content, b"private file content")
        self.assertEqual(
            requests[0].url.path,
            "/storage/v1/object/transferthat-files/files/private-file",
        )
        self.assertEqual(progress[-1], (len(content), len(content)))

    def test_private_download_rejects_file_over_limit(self):
        def handle_request(request):
            return httpx.Response(
                200,
                content=b"0123456789",
                headers={"content-length": "10"},
            )

        async def run():
            client = httpx.AsyncClient(
                transport=httpx.MockTransport(handle_request)
            )
            storage = SupabaseFileStorage(
                "https://project.example",
                "sb_secret_test-key",
                "transferthat-files",
                client=client,
            )
            try:
                await storage.download_object("files/large", 5)
            finally:
                await storage.close()

        with self.assertRaisesRegex(FileStorageError, "download limit"):
            asyncio.run(run())

    def test_signed_url_expiry_is_clamped(self):
        requests = []

        def handle_request(request):
            requests.append(request)
            return httpx.Response(
                200,
                json={"signedURL": "/object/sign/bucket/files/key?token=x"},
            )

        async def run():
            client = httpx.AsyncClient(
                transport=httpx.MockTransport(handle_request)
            )
            storage = SupabaseFileStorage(
                "https://project.example",
                "service-role-test-key",
                "bucket",
                client=client,
            )
            await storage.create_download_url(
                "files/key",
                "name.txt",
                expires_in=999999,
            )
            await storage.close()

        asyncio.run(run())
        self.assertEqual(
            requests[0].read(),
            b'{"expiresIn":604800}',
        )


class FakeStore:

    def __init__(self):
        self.expired = ["files/old-object"]
        self.removed = []

    async def get_expired_file_objects(self, now, limit=25):
        return self.expired[:limit]

    async def remove_file_expiry(self, object_key):
        self.removed.append(object_key)


class FakeFileStorage:

    def __init__(self):
        self.deleted = []

    async def delete_object(self, object_key):
        self.deleted.append(object_key)


class ExpiredFileCleanupTests(unittest.IsolatedAsyncioTestCase):

    async def test_expired_objects_are_deleted_and_removed_from_queue(self):
        store = FakeStore()
        storage = FakeFileStorage()

        deleted = await cleanup_expired_files(store, storage)

        self.assertEqual(deleted, 1)
        self.assertEqual(storage.deleted, ["files/old-object"])
        self.assertEqual(store.removed, ["files/old-object"])




class ApplicationRouteTests(unittest.TestCase):

    def test_file_upload_and_code_retrieval_routes_are_distinct(self):
        from unittest.mock import patch

        from app.config import Settings
        from app.main import create_app

        values = {
            "PUBLIC_BASE_URL": "https://transferthat.example",
            "APP_SECRET": "test-secret",
        }

        with patch.dict("os.environ", values, clear=True):
            application = create_app(Settings.from_environment())

        registered = {
            (route.path, method)
            for route in application.routes
            for method in getattr(route, "methods", set())
        }

        self.assertIn(("/api/files", "POST"), registered)
        self.assertIn(("/api/retrieve", "POST"), registered)
        self.assertIn(("/s/{token}", "GET"), registered)


if __name__ == "__main__":
    unittest.main()
