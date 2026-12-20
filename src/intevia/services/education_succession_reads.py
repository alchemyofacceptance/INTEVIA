"""Read a proposed Curriculum handover and its eligible organisation decisions."""

from dataclasses import dataclass, field
from datetime import datetime
from uuid import UUID

from django.db import transaction

from core import models
from .education_grant import destination
from src.intevia.services import cq_reads, discussion, discussion_posts
from src.intevia.services._record_names import full_name_and_short_label
from src.intevia.services.clock import database_now
from src.intevia.services.education_circle_authority import (
    lock_scope, operating, require, settings_route, unmanaged,
)
from src.intevia.services.education_curriculum_commands import Vote, _anchor, _owned, succession_wording


@dataclass(frozen=True)
class CarriedVote:
    title: str
    decided_at: datetime
    vote: Vote = field(repr=False)


@dataclass(frozen=True)
class SuccessionProposal:
    text: str
    binding: str = field(repr=False)
    vote_required: bool
    choices: tuple[CarriedVote, ...]


# Shortlist only the organisation's settlements on the exact opening version put to vote.
# The two independent admission decisions and the carried result still govern disclosure.
_CANDIDATES = """
    SELECT a.thread_uuid, a.act_uuid
      FROM public.core_cqact a
      JOIN public.core_discboard b ON b.board_uuid=a.board_uuid
      JOIN public.core_cqact ballot ON ballot.board_uuid=a.board_uuid
           AND ballot.thread_uuid=a.thread_uuid AND ballot.act_uuid=(a.facts->>'ballot')::uuid
           AND ballot.operation IN ('PROCEED','OPEN_VOTE','REOPEN_VOTE')
      JOIN public.discp_posts opening ON opening.thread_uuid=a.thread_uuid AND opening.post_number=1
      JOIN public.core_discpostversion v ON v.post_uuid=opening.post_uuid
           AND v.version_uuid=(ballot.facts->>'version')::uuid
      JOIN public.core_discbody body ON body.version_uuid=v.version_uuid
     WHERE b.organism_id=%s AND b.circle_id IS NULL AND a.operation='SETTLE' AND body.markdown=%s
     ORDER BY a.effective_at DESC, a.act_uuid
"""


def _choices(scope, lo, binding):
    choices = []
    for row in discussion._rows(_CANDIDATES, [lo.pk, binding]):
        vote = Vote(UUID(str(row["thread_uuid"])), UUID(str(row["act_uuid"])))
        reference = f"vote:{vote.thread}:{vote.result}"
        if models.CurriculumVersion.objects.filter(succession_reference=reference).exists():
            continue
        journey = dict(credential=scope.credential, organism_uuid=lo.organism_id, thread_uuid=vote.thread)
        try:
            result = cq_reads.result_post(**journey, result_uuid=vote.result, detail=True)
            if not result.get("carried_no_attached_act") or result.get("wording") != binding:
                continue
            title = discussion_posts.read_thread(**journey)["topic"]["title"]
        except discussion.DiscussionUnavailable:
            continue
        if title and title.strip():
            choices.append(CarriedVote(title, result["effective_at"], vote))
    return tuple(choices)


@transaction.atomic
def succession_proposal(*, scope, curriculum, expected, new_circle, reason):
    lo, actor, old = lock_scope(scope, successor=new_circle)
    route = settings_route(lo, actor, presenting=True)
    require(type(new_circle) is UUID and new_circle != old.circle_uuid and type(expected) is str
            and type(reason) is str and reason.strip() and "\x00" not in reason)
    anchor = _anchor(lo, curriculum)
    current = _owned(anchor, old)
    require(current.lineage_reference == expected and unmanaged(lo, old))
    successor = models.Circle.objects.filter(parent_organism=lo, circle_uuid=new_circle).first()
    require(successor)
    at = database_now()
    operating("default", lo, successor, at)
    grant = destination(lo, successor, at)
    before, _ = full_name_and_short_label(owner_id=lo.pk, cut=at, circle=old)
    after, _ = full_name_and_short_label(owner_id=lo.pk, cut=at, circle=successor)
    require(before and after)
    text = (f'We propose that {after} take over responsibility for the curriculum “{current.name}” '
            f'from {before}.\n\nWhy we propose this\n{reason}')
    binding = succession_wording(lo.organism_id, anchor.curriculum_uuid, current.lineage_reference,
                                 old.circle_uuid, successor.circle_uuid, reason, grant=grant)
    choices = _choices(scope, lo, binding) if route[0] else ()
    operating("default", lo, successor, database_now())
    require(destination(lo, successor, database_now()) == grant)
    require(unmanaged(lo, old) and _owned(anchor, old).pk == current.pk)
    require(settings_route(lo, actor, presenting=True) == route)
    return SuccessionProposal(text, binding, route[0], choices)
