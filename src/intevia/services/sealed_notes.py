from secrets import token_bytes

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from django.db import connection
from django.views.decorators.debug import sensitive_variables

from src.intevia.services import sealed_board as seals, sealed_versions as versions

TYPES = {'REASON': 'Reason', 'QUESTION': 'Question', 'REPLY': 'Reply',
         'CONFLICT': 'Conflict of interest', 'REVIEW': 'Review'}


def _label(key, request, actor, purpose, number):
    return f'intevia:sealed-note:1:{key}:{request}:{actor}:{purpose}:{number}'.encode('ascii')


@sensitive_variables()
def notes(ids, key):
    keys = versions._keys()
    with connection.cursor() as cursor:
        cursor.execute("""SELECT n.request_uuid,n.actor_id,n.purpose,n.key_number,n.envelope,n.recorded_at
                          FROM public.core_sealednote n JOIN public.core_boardseal s USING(seal_uuid)
                          WHERE n.seal_uuid=%s AND s.organism_id=%s AND s.board_id=%s
                          ORDER BY n.recorded_at,n.request_uuid""", [key, *ids[:2]])
        rows = cursor.fetchall()
    result = []
    for request, actor, purpose, number, envelope, at in rows:
        raw = bytes(envelope)
        try:
            text = AESGCM(keys[number]).decrypt(raw[:12], raw[12:], _label(key, request, actor, purpose, number))
            result.append(dict(request=request, actor=actor, label=TYPES[purpose], at=at, text=text.decode()))
        except (KeyError, ValueError, InvalidTag):
            raise seals.Unavailable from None
    return result


@sensitive_variables()
def append(user, org, board, key, request, purpose, text):
    seals._require(purpose in TYPES and text.strip() and len(text) <= 10000)
    with seals._access(user, org, board, commit=True) as ids:
        seals._require(seals._one("""SELECT 1 FROM public.core_sealedmotion m JOIN public.core_boardseal s USING(seal_uuid)
                                    WHERE m.seal_uuid=%s AND s.organism_id=%s AND s.board_id=%s""", key, *ids[:2]))
        for entry in notes(ids, key):
            if entry['request'] == request:
                seals._require((entry['actor'], entry['label'], entry['text']) == (ids[2], TYPES[purpose], text))
                return
        keys = versions._keys()
        number = max(keys)
        nonce = token_bytes(12)
        label = _label(key, request, ids[2], purpose, number)
        encrypted = nonce + AESGCM(keys[number]).encrypt(nonce, text.encode(), label)
        seals._one("""INSERT INTO public.core_sealednote(request_uuid,seal_uuid,actor_id,purpose,key_number,envelope)
                      VALUES (%s,%s,%s,%s,%s,%s) RETURNING request_uuid""", request, key, ids[2], purpose, number, encrypted)
