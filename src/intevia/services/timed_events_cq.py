"""The CQ consumer of the TIMED EVENTS engine: the rule acts a CQ thread's deadlines owe.

Each purpose is the landed rule act for one head, made with the request key the
landed catch-up uses (``uuid5(head, "DISC2:<suffix>")``), so the engine and a manual
caller meet on the same key and the same act. The key is tried, without waiting,
before the LO, in the landed order. The act is made through the CQ service's public
entry for rule acts (``cq.record_rule_act``), on the engine's own connection.

PREPARATION_DUE and RESPONSE_DUE are registered in the engine's registry (migration
0093). SETTLE is not: a settlement that applies makes its implementation in the same
transaction, and that implementation takes locks the engine cannot try without
waiting. It stays on its landed route (``cq.catch_up``). The code for it here is
unreachable until a migration admits the purpose.
"""

import logging
from uuid import UUID, uuid5

from django.db import IntegrityError, transaction

from core.models import Identity
from src.intevia.services import cq
from src.intevia.services import timed_events as te

log = logging.getLogger(__name__)

# purpose -> (request key suffix, the argument that names the head, or None)
ACTS = {
    "PREPARATION_DUE": ("preparation-due", None),
    "RESPONSE_DUE": ("response-due", "window"),
    "SETTLE": ("settle", "ballot"),
}
# Refusals a blocked election gives when its ballot is settled. The landed catch-up
# passes over an item refused with one of these; so does the engine (read at source,
# services/cq.py, catch_up).
BLOCKED_ELECTION = frozenset(cq.ELECTION_METHOD_MESSAGES) | {
    "ELECT_EMPTY", "ELECT_NOTICE", "ELECT_CHANGED", "ELECT_CITATION", "ELECT_OCCUPIED", "ELECT_TERM", "ELECT_HANDOVER",
    "ELECT_HANDOVER_UNKNOWN", "ELECT_GOVERNANCE", "ELECT_VACANCY_BOARD", "ELECT_VACANCY_LINK",
    "ELECT_VACANCY_NOMINEE", "ELECT_VACANCY_ROUTE", "ELECT_VACANCY_HOLD"}
# Refusals the landed CQ writer and its completeness check give for a rule act.
RULE_ACT_REFUSALS = ("DISC_UNAVAILABLE", "CQ_PREPARATION", "CQ_RESPONSE_DUE", "CQ_REQUEST", "CQ_COMPLETE",
                     "CQ_RESTRICTED", "CQ_PROBATION", "CQ_INPUT")


def _key(purpose, occurrence):
    """Return the same UUID5 request key as manual catch-up.

    Parse the occurrence text as the namespace UUID. The name
    is "DISC2:" followed by the purpose's suffix in ACTS.
    Malformed UUID text raises ValueError. With valid text,
    an unknown purpose name raises KeyError.
    """
    return uuid5(UUID(occurrence), "DISC2:" + ACTS[purpose][0])


def try_request_key(*, alias, organism_id, item):
    """Before the LO: try the landed request lock for this act's key. False means a caller holds it."""
    key = _key(item["purpose"], item["occurrence"])
    return bool(te._rows(alias, "SELECT pg_try_advisory_xact_lock(hashtextextended('DISC1:request:'||%s::text,0)) AS held",
                         [str(key)])[0]["held"])


def rule_act(*, alias, organism_id, enterer_id, purpose, source_ref, occurrence, due_at, known):
    """Make the rule act this head owes, as the landed catch-up makes it."""
    head = te._rows(alias, """SELECT lo.organism_id AS owner, h.board_uuid, h.thread_uuid
        FROM public.cq_phases h JOIN public.core_livingorganism lo ON lo.id=h.organism_id
        WHERE h.organism_id=%s AND h.thread_uuid::text=%s AND h.act_uuid::text=%s""",
                    [organism_id, source_ref, occurrence])
    if not head:
        return te.Opening(te.NOT_DUE)
    key = _key(purpose, occurrence)
    named = ACTS[purpose][1]
    actor = Identity.objects.using(alias).get(pk=enterer_id)
    try:
        with transaction.atomic(using=alias):
            cq.record_rule_act(alias=alias, actor=actor, organism_uuid=head[0]["owner"], board_uuid=head[0]["board_uuid"],
                               thread_uuid=head[0]["thread_uuid"], operation=purpose, key=key,
                               args={named: occurrence} if named else {}, received=known)
    except IntegrityError as error:
        code = getattr(getattr(error.__cause__, "diag", None), "message_primary", None)
        if purpose == "SETTLE" and code in BLOCKED_ELECTION:
            return te.Opening(te.BLOCKED, code=code)
        raise
    # A settlement another route made has its own id; it is matched by its ballot.
    effect = te._rows(alias, """SELECT a.act_uuid::text AS effect, public.te_made_here('core_cqact',a.act_uuid::text) AS made
        FROM public.core_cqact a WHERE a.organism_id=%s AND a.operation=%s
        AND (a.act_uuid=%s OR (%s='SETTLE' AND a.request->>'ballot'=%s))""",
                      [organism_id, purpose, key, purpose, occurrence])
    if not effect:
        return te.Opening(te.NOT_DUE)
    return te.Opening(te.OPENED if effect[0]["made"] else te.FOUND_DONE, effect_ref=effect[0]["effect"])


for _purpose in ACTS:
    te.register("CQ", _purpose, rule_act, before_lo=try_request_key,
                refusals=(*RULE_ACT_REFUSALS, *(BLOCKED_ELECTION if _purpose == "SETTLE" else ())))


# A separate clock route for meetings. Do not enable general SETTLE on the
# response-close engine. Meetings can owe a closing list without any Topic.
_MEETING_DUE = """
WITH clock AS (SELECT public.intevia_clock_statement() AS t),
 rooms AS (
 SELECT m.id,m.meeting_uuid,m.starts_at+interval '12 hours' AS ends,
        lo.id AS owner_id,lo.organism_id AS owner,t
 FROM public.core_boardmeeting m JOIN public.core_circle c ON c.id=m.board_id
 JOIN public.core_livingorganism lo ON lo.id=c.parent_organism_id CROSS JOIN clock
 WHERE (%(meeting)s::bigint IS NULL OR m.id=%(meeting)s)
 AND (%(person)s::bigint IS NULL OR public.disc_member_state(lo.id,%(person)s,t)='ACTIVE')
 ), work AS (
 SELECT r.*,h.phase AS task,h.act_uuid AS occurrence,h.board_uuid,h.thread_uuid,
        x.request_uuid AS motion,a.facts->>'ballot' AS ballot
 FROM rooms r JOIN public.core_meetingmotion x ON x.meeting_id=r.id
 JOIN public.cq_phases h USING(thread_uuid) JOIN public.core_cqact a USING(act_uuid)
 WHERE (NOT public.c500_governed_topic(h.thread_uuid) OR public.c500_recovery_state(r.owner_id)='OPEN')
 AND CASE h.phase WHEN 'VOTING' THEN public.cq_can_settle(h.act_uuid,r.t)
     WHEN 'AWAITING_CAST' THEN public.meeting_cast_terms(a,r.t)->>'reason' IS NOT NULL
     ELSE false END
 UNION ALL
 SELECT r.*,'END',r.meeting_uuid,NULL,NULL,NULL,NULL FROM rooms r WHERE r.ends<=r.t
 AND NOT EXISTS(SELECT FROM public.core_boardmeetingclose z WHERE z.meeting_id=r.id)
 AND NOT EXISTS(SELECT FROM public.core_meetingmotion x JOIN public.cq_phases h USING(thread_uuid)
                WHERE x.meeting_id=r.id AND h.phase='VOTING')
 )
SELECT * FROM work ORDER BY ends,id,task='END'
"""


def _meeting_due(person=None, meeting=None):
    return te._rows("default", _MEETING_DUE, dict(person=person, meeting=meeting))


def _enterer(owner_id, person):
    rows = te._rows("default", """SELECT i.id FROM public.core_organismmembership j
        JOIN public.core_identity i ON i.id=j.identity_id JOIN public.auth_user u ON u.id=i.credential_id
        WHERE j.living_organism_id=%s AND i.access_state='active' AND u.is_active
        AND (%s::bigint IS NULL OR i.id=%s)
        AND public.disc_member_state(j.living_organism_id,i.id,public.intevia_clock_statement())='ACTIVE'
        ORDER BY j.id LIMIT 1""", [owner_id, person, person])
    return Identity.objects.get(pk=rows[0]["id"]) if rows else None


@transaction.atomic
def _meeting_act(hint, person=None):
    from core import board_meetings, models, meeting_vote

    task, head = hint["task"], hint["occurrence"]
    key = uuid5(head, {"VOTING": "DISC2:settle", "AWAITING_CAST": "MEETING:unused", "END": "MEETING:close"}[task])
    held = te._rows("default", "SELECT pg_try_advisory_xact_lock(hashtextextended('DISC1:request:'||%s::text,0)) AS held",
                    [str(key)])[0]["held"]
    if not held or not te._try_organism("default", hint["owner_id"]):
        return False
    item = next((i for i in _meeting_due(person, hint["id"])
                 if i["occurrence"] == head and i["task"] == task and i["owner_id"] == hint["owner_id"]), None)
    if item is None:
        return False
    if task == "END":
        meeting = board_meetings._locked(models.BoardMeeting(pk=item["id"]))
        end = board_meetings._freeze(meeting)
        if end.closed_at != item["ends"]:
            raise RuntimeError("Unexpected meeting cut")
        return True
    actor = _enterer(item["owner_id"], person)
    if not actor:
        return False
    if task == "VOTING":
        cq.record_rule_act(alias="default", actor=actor, organism_uuid=item["owner"], board_uuid=item["board_uuid"],
                           thread_uuid=item["thread_uuid"], operation="SETTLE", key=key,
                           args={"ballot": str(head)}, received=item["t"])
    else:
        motion = models.MeetingMotion.objects.get(request_uuid=item["motion"], meeting_id=item["id"])
        meeting_vote._send(motion, actor, key, "SETTLE", dict(ballot=item["ballot"], tie=str(head)))
    proof = te._rows("default", """SELECT 1 FROM public.core_cqact WHERE act_uuid=%s AND thread_uuid=%s
        AND organism_id=%s AND authority_source->>'kind'='RULE' AND operation IN ('MEETING_TIE','SETTLE')
        AND coalesce(request->>'tie',request->>'ballot')=%s""", [key, item["thread_uuid"], item["owner_id"], str(head)])
    if not proof:
        raise RuntimeError("The meeting occurrence has no matching act")
    return True


def _meeting_try(hint, person):
    try:
        return int(_meeting_act(hint, person))
    except Exception as exc:
        # One meeting that cannot be finished must not hold up the others, or an ordinary vote.
        log.error("Due meeting work failed. %s %s %s", hint["task"], hint["meeting_uuid"], type(exc).__name__)
        return 0


def wake_meetings(*, person=None):
    changed = 0
    for item in _meeting_due(person):
        if _meeting_try(item, person):
            changed += 1
            # A delayed ballot cut can expose an already expired tie.
            if item["task"] == "VOTING":
                for next_item in _meeting_due(person, item["id"]):
                    if next_item["task"] in ("AWAITING_CAST", "END"):
                        changed += _meeting_try(next_item, person)
    return changed
