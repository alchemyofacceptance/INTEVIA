from dataclasses import dataclass
from datetime import timezone
from uuid import UUID, uuid5

from django.core import signing
from django.views.decorators.debug import sensitive_variables

from src.intevia.services import cq, discussion, discussion_posts, sealed_board as seals, sealed_versions as words
from src.intevia.services.sealed_board import _one, _require, Unavailable


MARKER = 'The details are in the sealed Board record.'


@dataclass(frozen=True)
class Motion:
    seal: UUID
    thread: UUID
    version: UUID
    question: str
    versions: list
    fingerprint: bytes
    request: UUID
    actor: int


def find(*, thread=None, seal=None):
    row = _one("""SELECT seal_uuid,thread_uuid,version_uuid,question,versions,fingerprint,request_uuid,actor_id
                  FROM public.core_sealedmotion WHERE thread_uuid=%s OR seal_uuid=%s""", thread, seal)
    return Motion(*row) if row else None


def authority(ids):
    return _one("""SELECT public.sealing_office(%s,%s,%s,NULL,public.intevia_clock_instant())""", *ids)[0]


@sensitive_variables()
def cut(ids, key, motion=None):
    history = words._history(ids, key, words._keys(), upto=len(motion.versions) if motion else None)
    _require(history)
    versions = [v.version for v in history]
    digest = bytes(_one('SELECT public.sealed_cut(%s,%s)', key, len(versions))[0])
    if motion:
        _require(versions == motion.versions and digest == bytes(motion.fingerprint))
        _require(_one("""SELECT 1 FROM public.discp_posts p JOIN public.core_discbody b USING(version_uuid)
                         WHERE p.thread_uuid=%s AND p.post_number=1 AND p.version_uuid=%s AND b.markdown=%s""",
                      motion.thread, motion.version, motion.question))
    # Replacing a post leaves it in the position of its first version.
    return tuple({v.item: v for v in history}.values()), versions, digest


@sensitive_variables()
def refer(credential, org, circle, key, nonce, expected):
    with seals._access(credential, org, circle, commit=True) as ids:
        _require(authority(ids))
        prior = find(seal=key)
        if prior:
            _require(prior.request == nonce and prior.actor == ids[2])
            cut(ids, key, prior)
            return prior
        _, versions, digest = cut(ids, key)
        _require(digest.hex() == expected)
        kind, number, now = _one("""SELECT kind,number,public.intevia_clock_instant()
                                   FROM public.core_boardseal WHERE seal_uuid=%s""", key)
        title = f'Sealed {kind.lower()} {number}'
        instant = now.astimezone(timezone.utc)
        date = f'{instant.day} {instant:%B %Y at %H:%M} UTC'
        subject = (f'sealed discussion {number} as it stood on {date}' if kind == 'DISCUSSION'
                   else f'edition {len(versions)} of sealed document {number}')
        question = f'Does the Board approve {subject}?'
        scope = dict(credential=credential, organism_uuid=org, circle_uuid=circle)
        discussion.ensure_board(**scope, request_uuid=uuid5(nonce, 'board'))
        category = next((r['category_uuid'] for r in discussion.board_categories(**scope)['categories']
                         if r['functional_code'] == 'DISCUSSION' and not r['retired']), None)
        _require(category)
        thread = uuid5(nonce, 'thread')
        topic = discussion_posts.start_topic(**scope, category_uuid=category, thread_uuid=thread,
            post_uuid=uuid5(nonce, 'post'), request_uuid=uuid5(nonce, 'topic'), title=title,
            markdown=question, topic_type='SUGGESTION')
        cq.put_forward(**scope, thread_uuid=thread, request_uuid=uuid5(nonce, 'vote'), version_uuid=topic['version'])
        _one("""INSERT INTO public.core_sealedmotion
                (seal_uuid,thread_uuid,version_uuid,request_uuid,actor_id,frozen_at,versions,fingerprint,question)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING thread_uuid""",
             key, thread, topic['version'], nonce, ids[2], now, versions, digest, question)
        return find(seal=key)


def ballot_for(motion):
    row = _one("""SELECT act_uuid FROM public.core_cqact WHERE thread_uuid=%s
                  AND operation IN ('PROCEED','OPEN_VOTE','REOPEN_VOTE') ORDER BY ordinal DESC LIMIT 1""",
               motion.thread)
    return row[0] if row else None


def binding(ids, motion, ballot):
    return [*ids, str(motion.thread), str(motion.version), bytes(motion.fingerprint).hex(), str(ballot)]


def verify_opening(ids, motion, ballot, receipt):
    try:
        data = signing.loads(receipt or '', salt='sealed.open')
    except signing.BadSignature:
        raise Unavailable from None
    _require(ballot and ballot_for(motion) == ballot and data == binding(ids, motion, ballot))
    cut(ids, motion.seal, motion)


def permit(ids, motion, ballot, receipt):
    verify_opening(ids, motion, ballot, receipt)
    _one("""SELECT set_config('intevia.sealed_opening',
            concat_ws(':',pg_current_xact_id(),%s::bigint,%s::uuid,%s::uuid),true)""", ids[2], motion.thread, ballot)
