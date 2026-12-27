"""Resolve a doubtful vote write against the primary before notifying an operator."""
from urllib.parse import quote, urlencode
from uuid import uuid5

from django.conf import settings
from django.db import DatabaseError, IntegrityError, InterfaceError, connection, transaction

from core.models import VoteResultIncident
from email_foundation import mail
from src.intevia.services import cq, cq_reads, discussion


KINDS = {"BUNDLED_BALLOT", "PUBLISH_AND_ADOPT_POLICY"}


def support_address():
    return settings.INTEVIA_SUPPORT_ADDRESS


def contact(reference, *, unknown):
    outcome = "Vote result could not be confirmed" if unknown else "Vote result could not be recorded"
    return "mailto:" + quote(support_address(), safe="@") + "?" + urlencode({"subject": f"{outcome} ({reference})"}, quote_via=quote)


def deliver(incident):
    """A console, test or switched-off backend, or a failed send, cannot acknowledge support."""
    if not mail.delivers():
        return False
    return mail.send_now(
        support_address(), f"Vote result could not be recorded ({incident.reference})",
        f"Operation: {incident.operation}\nVersion: {incident.version}\nGuard class: {incident.guard_class}")


def report_rollback(reference, operation, version, guard_class):
    """Record this incident once by its reference, tell Support's list, and try once to email the operator. True
    only where the email was taken by a real mail server and that was saved. For an incident already recorded it
    sends nothing and gives back what was saved then. False says that this is not known to be acknowledged, and
    not why."""
    # Commit the deduplication claim before attempting delivery. Do not resend
    # after a crash or a lost acknowledgement: the first attempt may have arrived.
    try:
        incident, created = VoteResultIncident.objects.get_or_create(
            reference=reference,
            defaults={"operation": operation, "version": version, "guard_class": guard_class},
        )
    except (DatabaseError, InterfaceError):
        return False
    if not created:
        return incident.acknowledged
    # Seen and acted on (C1-563): the incident is also a request in INTEVIA Support's list. It never raises.
    from core import support
    support.unrecorded_vote_result(reference, operation=operation, guard=guard_class)
    try:
        if deliver(incident) is True:
            return VoteResultIncident.objects.filter(pk=reference).update(acknowledged=True) == 1
    except Exception:
        # Operator diagnostics and the refused page must not echo exception text.
        return False
    return False


def resolve(*, credential, org, circle, thread, ballot, key, operation, error):
    """Read after the owner's transaction ends; serialise with any still-finishing commit."""
    reference = uuid5(ballot, "C1-500:result-support")
    unknown = {"state": "unknown", "reference": reference}
    if connection.in_atomic_block:
        return unknown
    try:
        connection.close()
        with transaction.atomic():
            actor = discussion._actor(credential)
            cq._lock(key, org)
            board = cq_reads._scope(actor, org, circle, thread)
            rows = discussion._rows("""
                SELECT opening.act_uuid, opening.facts->>'version' AS version, result.act_uuid AS result,
                       answer.act_uuid AS answer
                  FROM public.core_cqact opening
                  LEFT JOIN public.core_cqact result ON result.operation='SETTLE'
                   AND result.request->>'ballot'=opening.act_uuid::text
                   AND result.board_uuid=opening.board_uuid AND result.thread_uuid=opening.thread_uuid
                  LEFT JOIN public.core_cqact answer ON answer.act_uuid=%s AND answer.actor_id=%s
                   AND answer.operation='ANSWER' AND answer.request->>'ballot'=opening.act_uuid::text
                 WHERE opening.act_uuid=%s AND opening.board_uuid=%s AND opening.thread_uuid=%s
                   AND public.c500_ballot_instrument(opening.act_uuid)->>'kind' IN ('BUNDLED_BALLOT','PUBLISH_AND_ADOPT_POLICY')
                """, [key, actor.pk, ballot, board["board_uuid"], thread])
            if len(rows) != 1:
                return unknown
            row = rows[0]
            if row["result"]:
                return {"state": "saved", "result": row["result"]}
            if row["answer"]:
                return {"state": "answer"}
            if not row["version"]:
                return unknown
    except (DatabaseError, InterfaceError, discussion.DiscussionUnavailable):
        return unknown
    guard = "integrity" if isinstance(error, IntegrityError) else "database"
    acknowledged = report_rollback(reference, operation, row["version"], guard)
    return {"state": "rollback", "acknowledged": acknowledged, "reference": reference}
