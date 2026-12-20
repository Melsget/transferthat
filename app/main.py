"""FastAPI application for the website and Telegram webhook."""

from __future__ import annotations

import logging
import os
import secrets
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import (
    FastAPI,
    File,
    Header,
    HTTPException,
    Request,
    UploadFile,
)
from fastapi.responses import (
    FileResponse,
    JSONResponse,
    PlainTextResponse,
    RedirectResponse,
)
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.config import Settings
from app.file_storage import (
    FileStorageError,
    SupabaseFileStorage,
    cleanup_expired_files,
    sanitize_filename,
)
from app.security import fingerprint
from app.sharing import (
    CODE_PATTERN,
    ShareError,
    ShareService,
    TOKEN_PATTERN,
)
from app.storage import RedisStore, StorageError
from app.telegram_bot import (
    TelegramClient,
    TelegramError,
    TelegramHandler,
)


# HTTPX logs complete request URLs at INFO. Telegram embeds the bot token in
# its API URL path, so keep transport URLs out of production logs.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

logging.basicConfig(level=logging.INFO)

logger = logging.getLogger(__name__)

APP_DIR = Path(__file__).resolve().parent


class CreateShareBody(BaseModel):
    text: str = Field(max_length=100000)


class RetrieveShareBody(BaseModel):
    code: str = Field(min_length=4, max_length=12)


def create_app(settings: Settings | None = None) -> FastAPI:
    app_settings = settings or Settings.from_environment()

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        store = None
        telegram = None
        file_storage = None

        if (
            app_settings.app_secret
            == "local-development-secret-change-me"
            and os.getenv("RENDER")
        ):
            logger.warning(
                "APP_SECRET is using the development fallback; "
                "set a private production value."
            )

        if app_settings.redis_is_configured:
            store = RedisStore(
                app_settings.redis_rest_url,
                app_settings.redis_rest_token,
            )

            application.state.store = store

            application.state.shares = ShareService(
                store,
                app_settings,
            )

            try:
                if await store.ping():
                    logger.info(
                        "Connected to temporary share storage."
                    )

            except StorageError:
                logger.exception(
                    "Temporary storage connection check failed."
                )

        else:
            application.state.store = None
            application.state.shares = None

            logger.warning(
                "Redis is not configured. Website pages will load, "
                "but sharing is disabled."
            )

        if app_settings.file_storage_is_configured:
            try:
                file_storage = SupabaseFileStorage(
                    app_settings.supabase_url,
                    app_settings.supabase_secret_key,
                    app_settings.supabase_storage_bucket,
                )
                application.state.file_storage = file_storage
                logger.info(
                    "Supabase file storage is configured (bucket=%s).",
                    app_settings.supabase_storage_bucket,
                )

                if store:
                    await cleanup_expired_files(store, file_storage)

            except Exception:
                application.state.file_storage = None
                logger.exception(
                    "Supabase Storage could not be initialized; file sharing is disabled."
                )
        elif app_settings.supabase_url and not app_settings.supabase_url_is_valid:
            application.state.file_storage = None
            logger.warning(
                "File sharing is disabled because SUPABASE_URL is invalid. "
                "Set it to the Supabase project origin, such as "
                "https://<project-ref>.supabase.co."
            )
        else:
            application.state.file_storage = None
            logger.info(
                "File sharing is disabled until Supabase URL, secret key "
                "and Storage bucket are configured."
            )

        if app_settings.telegram_is_configured and store:
            telegram = TelegramClient(
                app_settings.telegram_bot_token
            )

            application.state.telegram = telegram
            application.state.telegram_handler = TelegramHandler(
                app_settings,
                store,
                application.state.shares,
                telegram,
                file_storage,
            )

            # Match MelsgetBot's working webhook layout: Telegram POSTs
            # to the service root while normal browser GETs still serve the site.
            webhook_url = app_settings.public_base_url

            try:
                await telegram.set_webhook(
                    webhook_url,
                    app_settings.telegram_webhook_secret,
                )

                webhook_info = await telegram.get_webhook_info()
                bot_info = await telegram.get_me()

                logger.info(
                    "Telegram webhook registered: url=%s allowed_updates=%s "
                    "pending=%s last_error=%s",
                    webhook_info.get("url"),
                    webhook_info.get("allowed_updates"),
                    webhook_info.get("pending_update_count"),
                    webhook_info.get("last_error_message"),
                )
                logger.info(
                    "Telegram bot group access: can_join_groups=%s "
                    "can_read_all_group_messages=%s",
                    bot_info.get("can_join_groups"),
                    bot_info.get("can_read_all_group_messages"),
                )

            except TelegramError:
                # A webhook problem should not take the website offline.
                logger.exception(
                    "Telegram webhook registration failed."
                )

        else:
            application.state.telegram = None
            application.state.telegram_handler = None

            if (
                app_settings.telegram_bot_token
                and not app_settings.telegram_webhook_secret
            ):
                logger.warning(
                    "Telegram webhook is disabled because "
                    "TELEGRAM_WEBHOOK_SECRET is not configured."
                )
            elif app_settings.telegram_is_configured and not store:
                logger.warning(
                    "Telegram webhook is disabled because Redis is not configured."
                )

        yield

        telegram_handler = getattr(
            application.state,
            "telegram_handler",
            None,
        )
        if telegram_handler is not None:
            await telegram_handler.close()

        if telegram:
            await telegram.close()

        if store:
            await store.close()

        if file_storage:
            await file_storage.close()

    application = FastAPI(
        title="TransferThat",
        description=(
            "Temporarily transfer text and files between devices "
            "and Telegram."
        ),
        version="1.0.0",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    application.state.settings = app_settings

    application.mount(
        "/static",
        StaticFiles(directory=APP_DIR / "static"),
        name="static",
    )

    @application.middleware("http")
    async def add_security_headers(request: Request, call_next):
        response = None

        if request.url.path == "/api/files":
            content_length = request.headers.get("content-length")

            if content_length:
                try:
                    request_size = int(content_length)
                except ValueError:
                    response = JSONResponse(
                        {"detail": "Invalid request size."},
                        status_code=400,
                    )

                maximum_request_size = (
                    app_settings.max_file_size_bytes + 1024 * 1024
                )

                if (
                    response is None
                    and request_size > maximum_request_size
                ):
                    response = JSONResponse(
                        {
                            "detail": (
                                "The file is too large. The maximum file size is "
                                f"{app_settings.max_file_size_bytes // (1024 * 1024)} MB."
                            )
                        },
                        status_code=413,
                    )

        if response is None:
            response = await call_next(request)

        response.headers.setdefault(
            "X-Content-Type-Options",
            "nosniff",
        )

        response.headers.setdefault(
            "X-Frame-Options",
            "DENY",
        )

        response.headers.setdefault(
            "Referrer-Policy",
            "no-referrer",
        )

        response.headers.setdefault(
            "Permissions-Policy",
            "camera=(), microphone=(), geolocation=()",
        )

        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; "
            "script-src 'self'; "
            "style-src 'self'; "
            "img-src 'self' data:; "
            "connect-src 'self'; "
            "base-uri 'self'; "
            "form-action 'self'; "
            "frame-ancestors 'none'",
        )

        if (
            request.url.path.startswith("/static/")
            and response.status_code == 200
        ):
            response.headers.setdefault(
                "Cache-Control",
                "public, max-age=3600",
            )

        else:
            response.headers.setdefault(
                "Cache-Control",
                "no-store",
            )

        return response

    def get_storage(request: Request) -> RedisStore:
        store = getattr(
            request.app.state,
            "store",
            None,
        )

        if store is None:
            raise HTTPException(
                status_code=503,
                detail="Temporary storage is not configured yet.",
            )

        return store

    def get_share_service(request: Request) -> ShareService:
        service = getattr(
            request.app.state,
            "shares",
            None,
        )

        if service is None:
            raise HTTPException(
                status_code=503,
                detail="Temporary storage is not configured yet.",
            )

        return service

    def get_request_fingerprint(request: Request) -> str:
        client_host = (
            request.client.host
            if request.client
            else "unknown"
        )

        return fingerprint(
            f"web:{client_host}",
            app_settings.app_secret,
        )

    async def enforce_limit(
        store: RedisStore,
        key: str,
        maximum: int,
        window_seconds: int,
    ) -> None:
        try:
            allowed = await store.allow_request(
                key,
                window_seconds,
                maximum,
            )

        except StorageError as exc:
            logger.exception(
                "Rate-limit storage request failed."
            )

            raise HTTPException(
                status_code=503,
                detail="The service is temporarily unavailable.",
            ) from exc

        if not allowed:
            raise HTTPException(
                status_code=429,
                detail="Too many requests. Please wait and try again.",
                headers={
                    "Retry-After": str(window_seconds)
                },
            )

    @application.api_route(
        "/health",
        methods=["GET", "HEAD"],
        include_in_schema=False,
    )
    async def health_check() -> PlainTextResponse:
        return PlainTextResponse("ok")

    @application.get(
        "/",
        include_in_schema=False,
    )
    async def homepage(request: Request) -> FileResponse:
        store = getattr(request.app.state, "store", None)
        file_storage = getattr(request.app.state, "file_storage", None)

        if store is not None and file_storage is not None:
            await cleanup_expired_files(store, file_storage)

        return FileResponse(
            APP_DIR / "templates" / "index.html"
        )

    @application.head("/", include_in_schema=False)
    async def homepage_head() -> PlainTextResponse:
        # Monitoring HEAD probes should not trigger expiry cleanup or load the page.
        return PlainTextResponse("")

    @application.get(
        "/s/{token}",
        include_in_schema=False,
    )
    async def share_page(
        token: str,
        request: Request,
    ):
        if not TOKEN_PATTERN.fullmatch(token):
            raise HTTPException(
                status_code=404,
                detail="Share not found.",
            )

        service = getattr(request.app.state, "shares", None)
        store = getattr(request.app.state, "store", None)
        file_storage = getattr(request.app.state, "file_storage", None)

        if store is not None and file_storage is not None:
            await cleanup_expired_files(store, file_storage)

        if service is not None:
            try:
                share = await service.get_by_token(token)
            except StorageError as exc:
                logger.exception("Share lookup failed.")
                raise HTTPException(
                    status_code=503,
                    detail="The share could not be opened right now.",
                ) from exc

            if share and share.get("type") == "file":
                if file_storage is None or store is None:
                    raise HTTPException(
                        status_code=503,
                        detail="File downloads are temporarily unavailable.",
                    )

                client_key = get_request_fingerprint(request)

                await enforce_limit(
                    store,
                    f"tt:{{limits}}:web:file-download:{client_key}",
                    app_settings.web_read_limit,
                    app_settings.web_read_window,
                )

                await enforce_limit(
                    store,
                    "tt:{limits}:file-downloads:monthly",
                    app_settings.file_download_monthly_limit,
                    30 * 86400,
                )

                remaining = max(
                    1,
                    int(share.get("expires_at", time.time()) - time.time()),
                )

                try:
                    download_url = await file_storage.create_download_url(
                        share["object_key"],
                        share["filename"],
                        expires_in=min(300, remaining),
                    )
                except FileStorageError as exc:
                    raise HTTPException(
                        status_code=503,
                        detail="The file download could not be prepared.",
                    ) from exc

                return RedirectResponse(
                    download_url,
                    status_code=302,
                    headers={
                        "Cache-Control": "no-store",
                        "Referrer-Policy": "no-referrer",
                    },
                )

        return FileResponse(
            APP_DIR / "templates" / "share.html"
        )

    @application.get(
        "/robots.txt",
        include_in_schema=False,
    )
    async def robots() -> PlainTextResponse:
        return PlainTextResponse(
            "User-agent: *\n"
            "Disallow: /s/\n"
            "Disallow: /api/\n"
            "Disallow: /telegram/\n"
        )

    @application.get("/api/config")
    async def public_config() -> dict[str, Any]:
        return {
            "code_length": app_settings.code_length,
            "minimum_code_length": 4,
            "maximum_code_length": 12,
            "max_text_length": app_settings.max_text_length,
            "share_ttl_seconds": app_settings.share_ttl_seconds,
            "file_sharing_enabled": (
                app_settings.file_storage_is_configured
                and app_settings.redis_is_configured
            ),
            "max_file_size_bytes": app_settings.max_file_size_bytes,
        }

    @application.post("/api/shares")
    async def create_share(
        body: CreateShareBody,
        request: Request,
    ) -> JSONResponse:
        if not body.text.strip():
            raise HTTPException(
                status_code=400,
                detail="Enter some text first.",
            )

        if len(body.text) > app_settings.max_text_length:
            raise HTTPException(
                status_code=413,
                detail=(
                    "Text is too long. The limit is "
                    f"{app_settings.max_text_length:,} characters."
                ),
            )

        store = get_storage(request)
        service = get_share_service(request)

        client_key = get_request_fingerprint(request)

        await enforce_limit(
            store,
            f"tt:{{limits}}:web:create:{client_key}",
            app_settings.web_create_limit,
            app_settings.web_create_window,
        )

        try:
            share = await service.create_share(
                body.text
            )

        except ShareError as exc:
            raise HTTPException(
                status_code=400,
                detail=str(exc),
            ) from exc

        except StorageError as exc:
            logger.exception(
                "Share creation failed because storage was unavailable."
            )

            raise HTTPException(
                status_code=503,
                detail="Sharing is temporarily unavailable.",
            ) from exc

        share_url = (
            f"{app_settings.public_base_url}"
            f"/s/{share['token']}"
        )

        return JSONResponse(
            {
                "share_url": share_url,
                "code": share["code"],
                "expires_at": share["expires_at"],
                "expires_in_seconds": app_settings.share_ttl_seconds,
            },
            headers={
                "Cache-Control": "no-store"
            },
        )

    @application.post("/api/files")
    async def create_file_share(
        request: Request,
        file: UploadFile = File(...),
    ) -> JSONResponse:
        file_storage = getattr(
            request.app.state,
            "file_storage",
            None,
        )

        if file_storage is None:
            raise HTTPException(
                status_code=503,
                detail="File sharing is not configured yet.",
            )

        store = get_storage(request)
        service = get_share_service(request)
        await cleanup_expired_files(store, file_storage)

        client_key = get_request_fingerprint(request)

        await enforce_limit(
            store,
            f"tt:{{limits}}:web:file-create:{client_key}",
            5,
            app_settings.web_create_window,
        )
        await enforce_limit(
            store,
            "tt:{limits}:file-uploads:daily",
            app_settings.file_upload_daily_limit,
            86400,
        )

        filename = sanitize_filename(file.filename)

        if (
            file.size is not None
            and file.size > app_settings.max_file_size_bytes
        ):
            await file.close()
            raise HTTPException(
                status_code=413,
                detail=(
                    "The file is too large. The maximum size is "
                    f"{app_settings.max_file_size_bytes // (1024 * 1024)} MB."
                ),
            )

        try:
            content = await file.read(
                app_settings.max_file_size_bytes + 1
            )
        finally:
            await file.close()

        if not content:
            raise HTTPException(
                status_code=400,
                detail="Choose a file before creating a share.",
            )

        if len(content) > app_settings.max_file_size_bytes:
            raise HTTPException(
                status_code=413,
                detail=(
                    "The file is too large. The maximum size is "
                    f"{app_settings.max_file_size_bytes // (1024 * 1024)} MB."
                ),
            )

        object_key = f"files/{secrets.token_urlsafe(24)}"
        uploaded = False
        expiry_tracked = False

        try:
            await file_storage.upload_object(
                object_key,
                content,
            )
            uploaded = True

            await store.track_file_expiry(
                object_key,
                int(time.time()) + app_settings.share_ttl_seconds + 10,
            )
            expiry_tracked = True

            share = await service.create_file_share(
                object_key=object_key,
                filename=filename,
                file_size=len(content),
            )

        except (FileStorageError, ShareError, StorageError) as exc:
            if uploaded:
                if not expiry_tracked:
                    try:
                        await store.track_file_expiry(
                            object_key,
                            int(time.time()) + app_settings.share_ttl_seconds + 10,
                        )
                        expiry_tracked = True
                    except StorageError:
                        logger.exception(
                            "Could not queue an uploaded file for expiry cleanup."
                        )

                try:
                    await file_storage.delete_object(object_key)
                except FileStorageError:
                    logger.exception(
                        "Uploaded file cleanup failed; its expiry entry is retained."
                    )
                else:
                    if expiry_tracked:
                        try:
                            await store.remove_file_expiry(object_key)
                        except StorageError:
                            logger.exception(
                                "Deleted file expiry entry could not be removed."
                            )

            if isinstance(exc, ShareError):
                raise HTTPException(
                    status_code=400,
                    detail=str(exc),
                ) from exc

            logger.exception("File share creation failed.")
            raise HTTPException(
                status_code=503,
                detail="The file share could not be created. Please try again.",
            ) from exc

        share_url = (
            f"{app_settings.public_base_url}/s/{share['token']}"
        )

        return JSONResponse(
            {
                "type": "file",
                "share_url": share_url,
                "code": share["code"],
                "filename": filename,
                "file_size": len(content),
                "expires_at": share["expires_at"],
                "expires_in_seconds": app_settings.share_ttl_seconds,
            },
            headers={
                "Cache-Control": "no-store"
            },
        )


    @application.post("/api/retrieve")
    async def retrieve_by_code(
        body: RetrieveShareBody,
        request: Request,
    ) -> dict[str, Any]:
        code = body.code.strip()

        if not CODE_PATTERN.fullmatch(code):
            raise HTTPException(
                status_code=400,
                detail="Enter a numeric code between 4 and 12 digits.",
            )

        store = get_storage(request)
        service = get_share_service(request)

        client_key = get_request_fingerprint(request)

        await enforce_limit(
            store,
            f"tt:{{limits}}:web:code:{client_key}",
            app_settings.web_code_read_limit,
            app_settings.web_code_read_window,
        )

        try:
            share = await service.get_by_code(code)

        except StorageError as exc:
            logger.exception(
                "Code retrieval failed because storage was unavailable."
            )

            raise HTTPException(
                status_code=503,
                detail="Retrieval is temporarily unavailable.",
            ) from exc

        if share is None:
            raise HTTPException(
                status_code=404,
                detail="No active share was found for that code.",
            )

        if share.get("type") == "file":
            return {
                "type": "file",
                "share_url": (
                    f"{app_settings.public_base_url}/s/{share['token']}"
                ),
                "filename": share["filename"],
                "file_size": share["file_size"],
            }

        return _public_share_data(share)

    @application.get("/api/shares/{token}")
    async def retrieve_by_token(
        token: str,
        request: Request,
    ) -> dict[str, Any]:
        if not TOKEN_PATTERN.fullmatch(token):
            raise HTTPException(
                status_code=404,
                detail="Share not found or expired.",
            )

        store = get_storage(request)
        service = get_share_service(request)

        client_key = get_request_fingerprint(request)

        await enforce_limit(
            store,
            f"tt:{{limits}}:web:read:{client_key}",
            app_settings.web_read_limit,
            app_settings.web_read_window,
        )

        try:
            share = await service.get_by_token(token)

        except StorageError as exc:
            logger.exception(
                "Link retrieval failed because storage was unavailable."
            )

            raise HTTPException(
                status_code=503,
                detail="Retrieval is temporarily unavailable.",
            ) from exc

        if share is None:
            raise HTTPException(
                status_code=404,
                detail="Share not found or expired.",
            )

        if share.get("type") == "file":
            raise HTTPException(
                status_code=404,
                detail="This share contains a file. Open its share link to download it.",
            )

        return _public_share_data(share)

    @application.post("/")
    @application.post("/telegram/webhook")
    async def telegram_webhook(
        request: Request,
        secret_header: str | None = Header(
            default=None,
            alias="X-Telegram-Bot-Api-Secret-Token",
        ),
    ) -> dict[str, Any]:
        telegram = getattr(
            request.app.state,
            "telegram",
            None,
        )

        store = getattr(
            request.app.state,
            "store",
            None,
        )

        shares = getattr(
            request.app.state,
            "shares",
            None,
        )
        handler = getattr(
            request.app.state,
            "telegram_handler",
            None,
        )

        if (
            telegram is None
            or store is None
            or shares is None
            or handler is None
        ):
            raise HTTPException(
                status_code=503,
                detail="Telegram integration is not ready.",
            )

        if not app_settings.telegram_webhook_secret:
            raise HTTPException(
                status_code=503,
                detail="Telegram webhook secret is not configured.",
            )

        if not secret_header or not secrets.compare_digest(
            secret_header,
            app_settings.telegram_webhook_secret,
        ):
            raise HTTPException(
                status_code=403,
                detail="Invalid webhook secret.",
            )

        try:
            update = await request.json()

        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail="Invalid JSON update.",
            ) from exc

        if not isinstance(update, dict):
            raise HTTPException(
                status_code=400,
                detail="Invalid update format.",
            )

        # Acknowledge group traffic immediately. Group messages are only
        # delivered when the bot's Telegram privacy mode allows them, and
        # they must never enter the private text-transfer workflow.
        message = update.get("message")
        if isinstance(message, dict):
            chat = message.get("chat") or {}
            if chat.get("type") in {"group", "supergroup", "channel"}:
                logger.debug(
                    "Received and ignored Telegram %s activity.",
                    chat.get("type"),
                )
                return {
                    "ok": True,
                    "ignored": True,
                }

        update_id = update.get("update_id")

        if not isinstance(update_id, int):
            raise HTTPException(
                status_code=400,
                detail="Update ID is missing.",
            )

        try:
            claimed = await store.claim_update(
                update_id
            )

            if not claimed:
                return {
                    "ok": True,
                    "duplicate": True,
                }

            await handler.handle_update(update)

            await store.complete_update(
                update_id
            )

        except (StorageError, TelegramError):
            await store.release_update(
                update_id
            )

            logger.exception(
                "Telegram webhook processing failed."
            )

            raise HTTPException(
                status_code=503,
                detail="Telegram update could not be processed.",
            )

        except Exception:
            await store.release_update(
                update_id
            )

            logger.exception(
                "Unexpected Telegram webhook error."
            )

            raise HTTPException(
                status_code=500,
                detail="Telegram update could not be processed.",
            )

        return {"ok": True}

    @application.get(
        "/health",
        include_in_schema=False,
    )
    async def health(request: Request) -> JSONResponse:
        store = getattr(
            request.app.state,
            "store",
            None,
        )

        if store is None:
            return JSONResponse(
                {"status": "storage_not_configured"},
                status_code=503,
            )

        try:
            if not await store.ping():
                return JSONResponse(
                    {"status": "storage_unavailable"},
                    status_code=503,
                )

        except StorageError:
            return JSONResponse(
                {"status": "storage_unavailable"},
                status_code=503,
            )

        return JSONResponse(
            {"status": "ok"}
        )

    return application


def _public_share_data(
    share: dict[str, Any],
) -> dict[str, Any]:
    import time

    return {
        "text": share["text"],
        "created_at": share["created_at"],
        "expires_at": share["expires_at"],
        "expires_in_seconds": max(
            0,
            int(share["expires_at"] - time.time()),
        ),
    }


app = create_app()
