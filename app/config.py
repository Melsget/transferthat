"""Application settings loaded from environment variables."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from urllib.parse import urlsplit


class ConfigurationError(ValueError):
    """Raised when an environment setting is invalid."""


def _read_int(name: str, default: int, minimum: int, maximum: int) -> int:
    raw_value = os.getenv(name, str(default)).strip()

    try:
        value = int(raw_value)
    except ValueError as exc:
        raise ConfigurationError(f"{name} must be a whole number.") from exc

    if not minimum <= value <= maximum:
        raise ConfigurationError(
            f"{name} must be between {minimum} and {maximum}."
        )

    return value


def _normalize_supabase_url(raw_value: str) -> str:
    """Normalize common Supabase URL input formats without exposing values."""
    value = raw_value.strip()

    # Accept a copied KEY=value line as well as the value alone.
    if value.startswith("SUPABASE_URL="):
        value = value.partition("=")[2].strip().strip("\"'")

    if not value:
        return ""

    if "://" not in value:
        # Supabase project references can be used in place of the full URL.
        if re.fullmatch(r"[A-Za-z0-9]{20}", value):
            value = f"{value}.supabase.co"
        value = f"https://{value}"

    return value.rstrip("/")


@dataclass(frozen=True)
class Settings:
    """Settings shared by the website, storage layer and Telegram bot."""

    public_base_url: str
    redis_rest_url: str
    redis_rest_token: str
    telegram_bot_token: str
    telegram_webhook_secret: str
    app_secret: str

    code_length: int
    share_ttl_seconds: int
    max_text_length: int

    supabase_url: str
    supabase_secret_key: str
    supabase_storage_bucket: str
    max_file_size_bytes: int
    file_upload_daily_limit: int
    file_download_monthly_limit: int

    web_create_limit: int
    web_create_window: int

    web_read_limit: int
    web_read_window: int

    web_code_read_limit: int
    web_code_read_window: int

    telegram_create_limit: int
    telegram_create_window: int

    telegram_read_limit: int
    telegram_read_window: int

    telegram_code_read_limit: int
    telegram_code_read_window: int

    @property
    def redis_is_configured(self) -> bool:
        return bool(self.redis_rest_url and self.redis_rest_token)

    @property
    def supabase_url_is_valid(self) -> bool:
        """Whether the Supabase setting is a clean HTTP(S) project origin."""
        try:
            parsed_url = urlsplit(self.supabase_url)
            hostname = parsed_url.hostname
            parsed_url.port  # Validate an optional port without using it.
        except ValueError:
            return False

        return bool(
            parsed_url.scheme in {"http", "https"}
            and parsed_url.netloc
            and hostname
            and not any(character.isspace() for character in parsed_url.netloc)
            and not any(character in hostname for character in "<>{}")
            and not parsed_url.username
            and not parsed_url.password
            and parsed_url.path in {"", "/"}
            and not parsed_url.query
            and not parsed_url.fragment
        )

    @property
    def file_storage_is_configured(self) -> bool:
        return bool(
            self.supabase_url_is_valid
            and self.supabase_secret_key
            and self.supabase_storage_bucket
        )

    @property
    def telegram_is_configured(self) -> bool:
        return bool(
            self.telegram_bot_token
            and self.telegram_webhook_secret
        )

    @classmethod
    def from_environment(cls) -> "Settings":
        public_url = (
            os.getenv("PUBLIC_BASE_URL")
            or os.getenv("RENDER_EXTERNAL_URL")
            or "http://127.0.0.1:8000"
        ).strip().rstrip("/")

        parsed_url = urlsplit(public_url)

        if parsed_url.scheme not in {"http", "https"} or not parsed_url.netloc:
            raise ConfigurationError(
                "PUBLIC_BASE_URL must be an HTTP or HTTPS website origin."
            )

        if parsed_url.path or parsed_url.query or parsed_url.fragment:
            raise ConfigurationError(
                "PUBLIC_BASE_URL must not include a path, query or fragment."
            )

        if parsed_url.username or parsed_url.password:
            raise ConfigurationError(
                "PUBLIC_BASE_URL must not contain URL credentials."
            )

        app_secret = (
            os.getenv("APP_SECRET", "").strip()
            or "local-development-secret-change-me"
        )

        return cls(
            public_base_url=public_url,

            redis_rest_url=os.getenv(
                "UPSTASH_REDIS_REST_URL", ""
            ).strip().rstrip("/"),

            redis_rest_token=os.getenv(
                "UPSTASH_REDIS_REST_TOKEN", ""
            ).strip(),

            telegram_bot_token=os.getenv(
                "TELEGRAM_BOT_TOKEN", ""
            ).strip(),

            telegram_webhook_secret=os.getenv(
                "TELEGRAM_WEBHOOK_SECRET", ""
            ).strip(),

            app_secret=app_secret,

            code_length=_read_int(
                "CODE_LENGTH", 4, 4, 12
            ),

            share_ttl_seconds=_read_int(
                "SHARE_TTL_SECONDS", 3600, 60, 604800
            ),

            max_text_length=_read_int(
                "MAX_TEXT_LENGTH", 20000, 100, 100000
            ),

            supabase_url=_normalize_supabase_url(
                os.getenv("SUPABASE_URL", "")
            ),
            supabase_secret_key=(
                os.getenv("SUPABASE_SECRET_KEY", "").strip()
                or os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip()
            ),
            supabase_storage_bucket=(
                os.getenv("SUPABASE_STORAGE_BUCKET", "transferthat-files").strip()
            ),
            max_file_size_bytes=(
                _read_int("MAX_FILE_SIZE_MB", 20, 1, 20) * 1024 * 1024
            ),
            file_upload_daily_limit=_read_int(
                "FILE_UPLOAD_DAILY_LIMIT", 10, 1, 25
            ),
            file_download_monthly_limit=_read_int(
                "FILE_DOWNLOAD_MONTHLY_LIMIT", 200, 1, 250
            ),

            web_create_limit=_read_int(
                "WEB_CREATE_LIMIT", 20, 1, 1000
            ),

            web_create_window=_read_int(
                "WEB_CREATE_WINDOW", 3600, 60, 86400
            ),

            web_read_limit=_read_int(
                "WEB_READ_LIMIT", 40, 1, 1000
            ),

            web_read_window=_read_int(
                "WEB_READ_WINDOW", 60, 10, 3600
            ),

            web_code_read_limit=_read_int(
                "WEB_CODE_READ_LIMIT", 5, 1, 1000
            ),

            web_code_read_window=_read_int(
                "WEB_CODE_READ_WINDOW", 60, 10, 3600
            ),

            telegram_create_limit=_read_int(
                "TELEGRAM_CREATE_LIMIT", 20, 1, 1000
            ),

            telegram_create_window=_read_int(
                "TELEGRAM_CREATE_WINDOW", 3600, 60, 86400
            ),

            telegram_read_limit=_read_int(
                "TELEGRAM_READ_LIMIT", 40, 1, 1000
            ),

            telegram_read_window=_read_int(
                "TELEGRAM_READ_WINDOW", 60, 10, 3600
            ),

            telegram_code_read_limit=_read_int(
                "TELEGRAM_CODE_READ_LIMIT", 5, 1, 1000
            ),

            telegram_code_read_window=_read_int(
                "TELEGRAM_CODE_READ_WINDOW", 60, 10, 3600
            ),
        )
