"""Small checks shared by the account pages: an address, the site's own origin, a whole-number setting."""

import hashlib
import json
from urllib.parse import urlsplit

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.core.validators import validate_email


class MailRefused(ValueError):
    """A request was refused before anything was sent; no support case implied."""


def digest(value):
    return hashlib.sha256(
        json.dumps(
            value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, default=str
        ).encode()
    ).hexdigest()


def safe_header(value):
    if not isinstance(value, str) or any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise MailRefused(
            "Email was not requested: the address or header is invalid. No email was sent; correct the value and try again."
        )
    return value


def address(value):
    safe_header(value)
    if len(value) > 254:
        raise MailRefused(
            "Email was not requested: the address is too long. No email was sent; use one valid inbox address."
        )
    try:
        validate_email(value)
    except Exception as exc:
        raise MailRefused(
            "Email was not requested: use one valid inbox address. No email was sent; correct the address and try again."
        ) from exc
    # Preserve local-part case; do not silently equate addresses across Identities.
    local, domain = value.rsplit("@", 1)
    return local + "@" + domain.lower()


def privacy_notice_url():
    value = settings.INTEVIA_PRIVACY_NOTICE_URL
    return value if value.startswith("https://") else ""


def base_url():
    value = getattr(settings, "INTEVIA_EMAIL_BASE_URL", "http://localhost:8000")
    parsed = urlsplit(value)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or parsed.path not in {"", "/"}
    ):
        raise ImproperlyConfigured(
            "Email base URL must be an origin without credentials, path or query."
        )
    if parsed.scheme == "http" and parsed.hostname not in {
        "localhost",
        "127.0.0.1",
        "::1",
    }:
        raise ImproperlyConfigured(
            "Email links require HTTPS except on loopback development hosts."
        )
    return value.rstrip("/")


def number(name, default, minimum=1):
    value = getattr(settings, name, default)
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ImproperlyConfigured(
            name + " must be an integer within its allowed range."
        )
    return value
