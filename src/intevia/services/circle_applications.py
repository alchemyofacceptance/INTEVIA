"""Read and act on ordinary Circle applications under the actor and organisation locks."""

from dataclasses import dataclass

from django.db import DatabaseError, InterfaceError, connection, transaction
from django.db.models import OuterRef, Subquery

from core import models
from src.intevia.services import circle_commands, committee_refresh
from src.intevia.services import member_navigation as navigation
from src.intevia.services.circle_participation import CircleAccessRefused

_CONSENT = "circle-application:"


@dataclass(frozen=True)
class _Scope:
    circle: int
    member: int
    membership_uuid: object
    period: object
    active: bool
    eligible: bool
    seated: bool
    office: object
    has_other: bool


def _scope(actor, owner, at, circle):
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT c.id, m.id, m.membership_uuid, public.c1b_period_at(m.id, %(t)s, %(t)s),
                   public.circle_effective_state(c.id, %(t)s, %(t)s) = 'ACTIVE',
                   public.circle_eligible(c.id, m.id, %(t)s, %(t)s),
                   public.circle_place_at(c.id, m.id, %(t)s, %(t)s),
                   public.circle_current_office(c.id, %(person)s, %(t)s, %(t)s),
                   EXISTS (SELECT FROM public.circle_holders(c.id, %(t)s, %(t)s) h
                            WHERE h.person <> %(person)s)
              FROM public.core_circle c
              JOIN public.core_organismmembership m ON m.living_organism_id = c.parent_organism_id
             WHERE c.parent_organism_id = %(owner)s AND c.circle_uuid = %(circle)s AND c.kind = 'GENERIC'
               AND m.identity_id = %(person)s
               AND public.s015_fold_effective_state('core_organismmembership', m.id, %(t)s, %(t)s) = 'ACTIVE'
               AND public.s015_fold_effective_state('core_livingorganism', %(owner)s, %(t)s, %(t)s) = 'ACTIVE'
               AND NOT EXISTS (SELECT FROM public.cmt_mandates h
                                WHERE h.organism_id = %(owner)s AND h.circle_id = c.id)
            """,
            {"owner": owner, "person": actor.pk, "circle": circle, "t": at},
        )
        rows = cursor.fetchmany(2)
    return _Scope(*rows[0]) if len(rows) == 1 else None


def _requests(scope):
    decisions = models.CircleAdmissionDecision.objects.filter(request_id=OuterRef("pk"))
    return models.CircleJoinRequest.objects.filter(
        circle_id=scope.circle, initiated_by="CIRCLE_MEMBER",
    ).annotate(
        answer=Subquery(decisions.values("outcome")[:1]),
        answered_at=Subquery(decisions.values("recorded_at")[:1]),
    )


def _panel(actor, owner, at, circle):
    # Only called by the admitted, locked Circle read. Never put applications on the directory.
    scope = _scope(actor, owner, at, circle)
    if scope is None:
        return None
    try:
        with transaction.atomic():
            return _records(scope, at)
    except (DatabaseError, InterfaceError):
        return {"failed": True, "has_other": scope.has_other}


def _records(scope, at):
    requests = _requests(scope).filter(effective_at__lte=at, recorded_at__lte=at, received_at__lte=at)
    own = []
    waiting = []
    answered = []
    for row in requests.filter(membership_id=scope.member).order_by("-recorded_at", "-pk").values(
        "request_uuid", "answer", "join_message", "answered_at",
    ):
        if row["answer"] != "WITHDRAWN":
            own.append(row)
    if scope.office:
        rows = [
            row for row in requests.order_by("recorded_at", "pk").values(
                "request_uuid", "answer", "join_message", "recorded_at", "membership__identity_id",
            ) if row["answer"] != "WITHDRAWN"
        ]
        names = {}
        if rows:
            people = {row["membership__identity_id"] for row in rows}
            with connection.cursor() as cursor:
                cursor.execute("""
                    SELECT r.identity_id, r.display_name
                      FROM public.core_identityresolution r
                     WHERE r.identity_id = ANY(%s)
                       AND NOT EXISTS (SELECT FROM public.core_identityresolutionsevered z
                                        WHERE z.identity_id = r.identity_id)
                """, [list(people)])
                names = dict(cursor.fetchall())
        for row in rows:
            row["name"] = (names.get(row.pop("membership__identity_id")) or "").strip() or "Member"
            (waiting if row["answer"] is None else answered).append(row)
    pending = [row for row in own if row["answer"] is None]
    return {
        "period": str(scope.period), "office": scope.office, "waiting": waiting, "answered": answered,
        "pending": pending, "history": [row for row in own if row["answer"] in ("ACCEPT", "DECLINE")],
        "can_ask": scope.active and scope.eligible and not scope.seated and not pending,
        "active": scope.active, "has_other": scope.has_other,
    }


def _ask(scope, args, message, reason_valid):
    prior = _requests(scope).filter(request_uuid=args["request_uuid"]).first()
    consent = _CONSENT + str(args["request_uuid"])
    if prior is not None:
        if (prior.membership_id, prior.consent_reference, prior.join_message) != (scope.member, consent, message):
            return "invalid"
        return "replay"
    if not scope.active:
        return "closed"
    if not scope.eligible:
        return "ineligible"
    if scope.seated:
        return "joined"
    if _requests(scope).filter(membership_id=scope.member, answer__isnull=True).exists():
        return "waiting"
    if not reason_valid:
        return "reason"
    circle_commands.request_place(**args, membership_uuid=scope.membership_uuid, consent=consent, join_message=message)
    return "sent"


def _answer(scope, args, actor, action, office, at):
    if action in ("ACCEPT", "DECLINE"):
        if not scope.office or str(scope.office) != office:
            return "lost"
    elif action != "WITHDRAWN":
        return "invalid"
    row = _requests(scope).filter(request_uuid=args["request_uuid"]).first()
    if row is None or (action == "WITHDRAWN" and row.membership_id != scope.member):
        raise navigation.NavigationUnavailable()
    if row.answer is not None:
        if row.answer == action and models.CircleAdmissionDecision.objects.filter(
            request=row, deciding_identity=actor,
        ).exists():
            return "replay"
        return "withdraw_late" if action == "WITHDRAWN" else "answered"
    if action != "WITHDRAWN" and not scope.active:
        return "closed"
    if action == "ACCEPT":
        with connection.cursor() as cursor:
            cursor.execute(
                """SELECT public.circle_eligible(%s,%s,%s,%s) AND NOT public.circle_place_at(%s,%s,%s,%s)
                       AND public.c1b_period_at(%s,%s,%s) IS NOT DISTINCT FROM public.c1b_period_at(%s,%s,%s)""",
                [scope.circle, row.membership_id, at, at] * 2
                + [row.membership_id, row.effective_at, row.recorded_at, row.membership_id, at, at],
            )
            if not cursor.fetchone()[0]:
                return "cannot_admit"
        circle_commands.admit(**args)
    else:
        circle_commands.answer_application(**args, outcome=action)
    return action


def submit(*, credential, org, circle, action, anchor, period, office, message, reason_valid=True):
    # Serialize both the waiting check and the ordinary writer. A decision reuses its request anchor.
    with committee_refresh.atomic(CircleAccessRefused):
        actor, owner, at, state = navigation._admitted_scope(credential, org)
        if state == "PROBATIONARY":
            raise navigation.NavigationUnavailable()
        if state != "ACTIVE":
            return "lost" if action in ("ACCEPT", "DECLINE") else "ineligible"
        scope = _scope(actor, owner, at, circle)
        if scope is None:
            raise navigation.NavigationUnavailable()
        if str(scope.period) != period:
            return "invalid"
        args = {"credential": credential, "organism_uuid": org, "circle_uuid": circle, "request_uuid": anchor}
        if action == "ASK":
            return _ask(scope, args, message, reason_valid)
        return _answer(scope, args, actor, action, office, at)
