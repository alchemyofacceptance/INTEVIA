import json
from dataclasses import dataclass, field
from datetime import datetime
from secrets import token_bytes
from uuid import UUID, uuid4

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from django.conf import settings
from django.db import connection
from django.views.decorators.debug import sensitive_variables

from src.intevia.services.sealed_board import Unavailable, _access, _one, _require


@dataclass(frozen=True, repr=False)
class Version:
    version: UUID
    seal: UUID
    item: UUID
    previous: UUID | None
    ordinal: int
    request: UUID
    actor: int
    recorded_at: datetime
    title: str = field(repr=False)
    body: str = field(repr=False)


@sensitive_variables()
def _keys():
    # Separate hosted material. Neither Django signing nor second-step keys are a fallback.
    keys = getattr(settings, 'INTEVIA_SEALED_BOARD_KEYS', None)
    _require(type(keys) is dict and keys and all(
        type(n) is int and 0 < n < 2**31 and type(k) is bytes and len(k) == 32
        for n, k in keys.items()))
    return keys


def _binding(header):
    return ('intevia:board:v1:' + ':'.join(map(str, header))).encode('ascii')


@sensitive_variables()
def _open(row, keys):
    *header, envelope, at = row
    key = keys.get(header[-1])
    _require(key is not None)
    data = bytes(envelope)
    try:
        plain = AESGCM(key).decrypt(data[:12], data[12:], _binding(header))
        title, body = json.loads(plain)
    except (InvalidTag, ValueError, TypeError):
        raise Unavailable() from None
    return Version(*header[:-1], at, title, body)


@sensitive_variables()
def _history(ids, seal, keys, *, upto=None):
    _require(type(seal) is UUID and _one("""
        SELECT 1 FROM public.core_boardseal WHERE seal_uuid=%s AND organism_id=%s AND board_id=%s
    """, seal, *ids[:2]))
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT version_uuid,seal_uuid,item_uuid,previous,ordinal,request_uuid,actor_id,
                   key_number,envelope,recorded_at
            FROM public.sealed_versions(%s,%s) WHERE (%s::bigint IS NULL OR ordinal<=%s) ORDER BY ordinal
        """, [seal, ids[2], upto, upto])
        rows = cursor.fetchall()
    opened = []
    heads = {}
    for ordinal, row in enumerate(rows, 1):
        entry = _open(row, keys)
        _require(entry.ordinal == ordinal and entry.seal == seal and entry.previous == heads.get(entry.item))
        heads[entry.item] = entry.version
        opened.append(entry)
    return tuple(opened)


@sensitive_variables()
def history(credential, organisation, board, seal):
    with _access(credential, organisation, board) as ids:
        return _history(ids, seal, _keys())


@sensitive_variables()
def save(credential, organisation, board, seal, request, *, title='', body, reply=False, previous=None):
    _require(type(request) is UUID and type(reply) is bool and (previous is None or type(previous) is UUID))
    _require(type(body) is str and body.strip() and type(title) is str and '\0' not in title and '\0' not in body)
    with _access(credential, organisation, board, commit=True) as ids:
        keys = _keys()
        history_rows = _history(ids, seal, keys)
        for old in history_rows:
            if old.request == request:
                _require((old.actor, old.previous, old.item != seal, old.title, old.body)
                         == (ids[2], previous, reply, title, body))
                return old.version

        # Neither an item ID nor an author is supplied by the editor.
        version = uuid4()
        if previous is not None:
            base = next((v for v in history_rows if v.version == previous), None)
            _require(base is not None and reply == (base.item != seal))
            item = base.item
        else:
            item = version if reply else seal
        _require(title == '' if reply else title.strip())
        number = max(keys)
        header = (version, seal, item, previous, len(history_rows) + 1, request, ids[2], number)
        nonce = token_bytes(12)
        try:
            plain = json.dumps([title, body], ensure_ascii=False).encode('utf-8')
            envelope = nonce + AESGCM(keys[number]).encrypt(nonce, plain, _binding(header))
        except (UnicodeError, OverflowError):
            raise Unavailable() from None
        _one("""
            INSERT INTO public.core_sealedversion
                (version_uuid,seal_uuid,item_uuid,previous,ordinal,request_uuid,actor_id,key_number,envelope)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING version_uuid
        """, *header, envelope)
        return version
