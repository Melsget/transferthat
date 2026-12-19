"""Small helpers for request fingerprints and URL validation."""

from __future__ import annotations

import hashlib
import hmac
import re
from urllib.parse import urlsplit

from app.sharing import TOKEN_PATTERN


CODE_INPUT_PATTERN = re.compile(r"^[0-9]{4,12}$")


def fingerprint(value: str, secret: str) -> str:
    """Return a one-way identifier for rate-limit keys."""

    digest = hmac.new(
        secret.encode("utf-8"),
        value.encode("utf-8"),
        hashlib.sha256,
    )

    return digest.hexdigest()[:32]


def extract_share_token(
    message_text: str,
    public_base_url: str,
) -> str | None:
    """Recognize only a complete share URL hosted on this application."""

    candidate = message_text.strip()

    try:
        parsed = urlsplit(candidate)
        configured = urlsplit(public_base_url)

    except ValueError:
        return None

    if parsed.scheme not in {"http", "https"}:
        return None

    if not parsed.netloc:
        return None

    if parsed.netloc.lower() != configured.netloc.lower():
        return None

    if parsed.username or parsed.password:
        return None

    match = re.fullmatch(
        r"/s/((?:[A-Za-z0-9_-]{12}|[A-Za-z0-9_-]{32}))/?",
        parsed.path,
    )

    if not match:
        return None

    token = match.group(1)

    if not TOKEN_PATTERN.fullmatch(token):
        return None

    return token
