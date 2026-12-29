"""A leader calls the exact ballot. Only committed results pass to the result reader."""
from uuid import UUID

from django.db import transaction

from core import meeting_vote as vote
from core.meeting_rules import Refused
from src.intevia.services import cq, discussion as disc


def count_now(motion, person, ballot, request_uuid):
    if not isinstance(ballot, UUID):
        raise Refused(cq.MESSAGES["CQ_ROOM_BALLOT"])
    return vote._command(motion, person, request_uuid, "SETTLE", dict(ballot=str(ballot), call=True))


@transaction.atomic
def outcome(motion, person, ballot):
    _, x = vote._current(motion, person)
    rows = disc._rows("""SELECT h.phase,h.act_uuid,a.facts->'count' AS count,
        a.facts->>'closed_at' AS closed_at,a.facts->>'count_trigger' AS reason
        FROM public.cq_phases h JOIN public.core_cqact a USING(act_uuid)
        WHERE h.thread_uuid=%s AND a.facts->>'ballot'=%s
        AND a.facts->>'motion'=%s""", [x.thread_uuid, str(ballot), str(x.request_uuid)])
    if not rows:
        raise Refused(cq.MESSAGES["CQ_ROOM_BALLOT"])
    row = rows[0]
    if row["phase"] != "RESULT":
        return dict(phase=row["phase"])
    return dict(row, result_uuid=row["act_uuid"])
