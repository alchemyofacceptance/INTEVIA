"""RFC 6238 with the authenticator app profile. Callers supply INTEVIA Clock time."""
import base64
import hashlib
import hmac
import re
import secrets
import struct


def new_secret():
    return secrets.token_bytes(20)


def _value(secret, counter):
    mac = hmac.digest(secret, struct.pack(">Q", counter), "sha1")
    offset = mac[-1] & 15
    return int.from_bytes(mac[offset:offset + 4], "big") & 0x7fffffff


def code(secret, counter):
    return f"{_value(secret, counter) % 1_000_000:06d}"


def matching_step(secret, submitted, instant):
    """Return the latest matching step. Never accept a non-ASCII or shortened code."""
    if not isinstance(submitted, str) or not re.fullmatch("[0-9]{6}", submitted):
        return None
    current = int(instant.timestamp()) // 30
    matches = [step for step in (current - 1, current, current + 1)
               if step >= 0 and hmac.compare_digest(code(secret, step), submitted)]
    return max(matches, default=None)


def recovery_codes():
    result = set()
    while len(result) < 10:
        result.add(base64.b32encode(secrets.token_bytes(10)).decode("ascii"))
    return tuple(sorted(result))


def recovery_digest(submitted):
    if not isinstance(submitted, str) or not re.fullmatch("[A-Za-z2-7]{16}", submitted):
        return None
    return hashlib.sha256(submitted.upper().encode("ascii")).hexdigest()
