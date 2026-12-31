from uuid import UUID, uuid5

from django.db import transaction

from core import meeting_vote as vote
from core.meeting_rules import Refused
from src.intevia.services import cq, discussion as disc
from src.intevia.services.person_names import board_names


@transaction.atomic
def offer(motion, person, ballot):
    meeting, x = vote._current(motion, person)
    rows = disc._rows("""SELECT public.meeting_cast_terms(a,public.intevia_clock_instant()) AS terms,
        a.facts->'frozen' AS figures FROM public.cq_phases h JOIN public.core_cqact a USING(act_uuid)
        WHERE h.thread_uuid=%s AND h.phase='AWAITING_CAST' AND a.facts->>'ballot'=%s""",
        [x.thread_uuid, str(ballot)])
    if not rows:
        raise Refused(cq.MESSAGES["CQ_ROOM_BALLOT"])
    terms = rows[0]["terms"]
    holder = terms["holder"]
    if person.pk != holder:
        terms["choices"] = []
    return dict(terms, name=board_names([holder], organisation=meeting.board.parent_organism_id)[holder], figures=rows[0]["figures"],
                tie=UUID(terms["tie"]), ballot=ballot)


def decide(motion, person, ballot, tie, choice, request_uuid):
    if choice not in ("QUALIFIED", "NOT_QUALIFIED") or not all(isinstance(k, UUID) for k in (tie, ballot)):
        raise Refused(cq.MESSAGES["CQ_ROOM_BALLOT"])
    return vote._command(motion, person, request_uuid, "SETTLE",
                         dict(tie=str(tie), ballot=str(ballot), choice=choice))


def finish_unused(motion, person, ballot, tie):
    if not all(isinstance(k, UUID) for k in (tie, ballot)):
        raise Refused(cq.MESSAGES["CQ_ROOM_BALLOT"])
    return vote._command(motion, person, uuid5(tie, "MEETING:unused"), "SETTLE",
                         dict(tie=str(tie), ballot=str(ballot)))
