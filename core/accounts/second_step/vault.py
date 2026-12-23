"""Seal only authenticator secrets. No default key and no connection to Django signing."""
from dataclasses import dataclass, field
import os
import re
import secrets
from uuid import UUID

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from django.core.exceptions import ImproperlyConfigured

CURRENT = "INTEVIA_SECOND_STEP_KEY"
PREVIOUS = CURRENT + "_PREVIOUS"


class CannotOpen(ValueError):
    """A sealed secret cannot be authenticated with the configured key versions."""


@dataclass(frozen=True)
class Sealed:
    version: int
    payload: bytes = field(repr=False)


def _refuse(name):
    raise ImproperlyConfigured(
        f"Fly Alpha did not start. Check {name}. No connection was opened. "
        "Use a distinct version and independent 32-byte key in version:lowercase-hex format."
    )


def _keys():
    keys = {}
    for name in (CURRENT, PREVIOUS):
        if name == PREVIOUS and name not in os.environ:
            continue
        raw = os.environ.get(name, "")
        match = re.fullmatch(r"([1-9][0-9]{0,8}):([0-9a-f]{64})", raw)
        if not match:
            _refuse(name)
        version, value = int(match[1]), bytes.fromhex(match[2])
        if version in keys or value in keys.values() or any(
            os.environ.get(other) in (raw, match[2])
            for other in ("DJANGO_SECRET_KEY", "INTEVIA_APPLICATION_LINK_SIGNING_KEY")
        ):
            _refuse(name)
        keys[version] = value
    return keys


def check_keys():
    _keys()


def _binding(identity_id, version):
    if not isinstance(identity_id, UUID):
        raise ValueError("An Identity UUID is required")
    return b"intevia:authenticator:" + identity_id.bytes + version.to_bytes(4, "big")


def seal(identity_id, secret):
    if not isinstance(secret, bytes) or len(secret) != 20:
        raise ValueError("Expected a 160-bit authenticator secret")
    version, key = next(iter(_keys().items()))
    nonce = secrets.token_bytes(12)
    encrypted = AESGCM(key).encrypt(nonce, secret, _binding(identity_id, version))
    return Sealed(version, nonce + encrypted)


def open_secret(identity_id, sealed):
    key = _keys().get(sealed.version)
    if key is None:
        raise CannotOpen("Authenticator key version is unavailable")
    data = bytes(sealed.payload)
    if len(data) != 48:
        raise CannotOpen("Invalid sealed authenticator length")
    try:
        return AESGCM(key).decrypt(data[:12], data[12:], _binding(identity_id, sealed.version))
    except InvalidTag:
        raise CannotOpen("Authenticator binding or authentication failed") from None
