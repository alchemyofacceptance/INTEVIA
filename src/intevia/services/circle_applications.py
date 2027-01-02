"""Read and act on ordinary Circle applications under the actor and organisation locks."""

from src.intevia.services.person_names import former_or_sql
from dataclasses import dataclass

from django.db import DatabaseError, InterfaceError, connection, transaction
from django.db.models import OuterRef, Subquery

from core import models
from src.intevia.services import circle_commands, circle_requests, committee_refresh
from src.intevia.services import member_navigation as navigation
from src.intevia.services.circle_participation import CircleAccessRefused

_CONSENT = "circle-application:"
# The Circles a member may ask to join. Applications has work of its own, and a Board seat is offered.
ASKED = ("GENERIC", "FINANCE", "OPERATIONS")


@dataclass(frozen=True)
class _Scope:
    """One person's standing in one ordinary Circle at a cut.

    Fields, in the order _scope selects them: the Circle and
    membership row ids, the membership UUID, the person's c1b
    membership period, whether the Circle is ACTIVE, whether
    the person is eligible for a place, whether they already
    hold one, the Circle Coordinator office they hold (None
    if none), and whether anyone else holds that office.
    """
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
    """Read one person's standing in a Circle they may ask to join.

    Return a _Scope only if exactly one row matches the
    organisation, Circle UUID and person. The organisation
    and membership must be ACTIVE at the given time. The
    Circle must be of a kind in ASKED, with no committee
    mandate on record for it in this organisation. The result says
    whether the Circle itself is ACTIVE.

    Return None for no match or more than one match.
    _panel then returns None. In submit, a missing scope
    raises NavigationUnavailable.

    This takes no locks. Callers hold the actor and
    organisation locks and pass the cut read after them.
    owner is the organisation's row id, circle a UUID and
    actor an object with pk. Database errors propagate.
    """
    return next(iter(_scopes(actor, owner, at, [circle]).values()), None)


@dataclass(frozen=True)
class _WaitingScope:
    circle: int
    member: int
    active: bool
    office: bool


def _scopes(actor, owner, at, circles, *, holders=None):
    # A single source for the one-Circle and all-Circle admission at the caller's locked cut.
    circles = list(circles)
    if not circles:
        return {}
    # Home already read circle_holders at this post-lock cut. For the GENERIC
    # Circles admitted below that is exactly circle_generic_offices. The same
    # ACTIVE organisation check required by circle_current_office is in admitted.
    # A waiting list needs neither an office UUID nor the application form fields.
    if holders is not None:
        shape = _WaitingScope
        held = [key for key, people in holders.items() if actor.pk in people]
        projection = """
            SELECT c.circle_uuid, c.id, m.id,
                   public.circle_effective_state(c.id, %(t)s, %(t)s) = 'ACTIVE',
                   c.id = ANY(%(held)s::bigint[])
        """
    else:
        shape = _Scope
        held = []
        projection = """
            SELECT c.circle_uuid, c.id, m.id, m.membership_uuid, m.period,
                   public.circle_effective_state(c.id, %(t)s, %(t)s) = 'ACTIVE',
                   public.circle_eligible(c.id, m.id, %(t)s, %(t)s),
                   public.circle_place_at(c.id, m.id, %(t)s, %(t)s),
                   CASE WHEN c.kind = 'GENERIC' THEN public.circle_current_office(c.id, %(person)s, %(t)s, %(t)s)
                        ELSE public.u4j_office(c.id, %(person)s, %(t)s, %(t)s) END,
                   EXISTS (SELECT FROM public.circle_holders(c.id, %(t)s, %(t)s) h
                            WHERE h.person <> %(person)s)
        """
    with connection.cursor() as cursor:
        cursor.execute(
            """
            WITH admitted AS MATERIALIZED (
                SELECT m.id, m.membership_uuid, public.c1b_period_at(m.id, %(t)s, %(t)s) AS period
                  FROM public.core_organismmembership m
                 WHERE m.living_organism_id=%(owner)s AND m.identity_id=%(person)s
                   AND public.s015_fold_effective_state('core_organismmembership', m.id, %(t)s, %(t)s)='ACTIVE'
                   AND public.s015_fold_effective_state('core_livingorganism', %(owner)s, %(t)s, %(t)s)='ACTIVE'
            )
            """ + projection + """
              FROM public.core_circle c
              CROSS JOIN admitted m
             WHERE c.parent_organism_id = %(owner)s AND c.circle_uuid = ANY(%(circles)s::uuid[]) AND c.kind = ANY(%(kinds)s)
               AND NOT EXISTS (SELECT FROM public.cmt_mandates h
                                WHERE h.organism_id = %(owner)s AND h.circle_id = c.id)
            """,
            {"owner": owner, "person": actor.pk, "circles": circles, "t": at, "held": held, "kinds": list(ASKED)},
        )
        groups = {}
        for circle_uuid, *row in cursor.fetchall():
            groups.setdefault(circle_uuid, []).append(row)
    return {circle_uuid: shape(*rows[0]) for circle_uuid, rows in groups.items() if len(rows) == 1}


def _requests(scope):
    """Return the Circle's member-initiated join requests.

    Each request is annotated with its admission decision, if
    any: answer (ACCEPT, DECLINE or WITHDRAWN) and answered_at
    (the decision's recorded time). No cut is applied here;
    callers filter by time where they need to.

    Returns an unordered QuerySet for callers to refine.
    answer and answered_at are None while a request is open.
    """
    return _requests_for([scope.circle])


def _requests_for(circles):
    decisions = models.CircleAdmissionDecision.objects.filter(request_id=OuterRef("pk"))
    # A request that closed because the person's data was removed waits for nobody (direction 236).
    closed = models.RemovalClosed.objects.filter(kind="CIRCLE_REQUEST").values("closed_uuid")
    return models.CircleJoinRequest.objects.filter(
        circle_id__in=circles, initiated_by="CIRCLE_MEMBER",
    ).exclude(request_uuid__in=closed).annotate(
        answer=Subquery(decisions.values("outcome")[:1]),
        answered_at=Subquery(decisions.values("recorded_at")[:1]),
        answered_by=Subquery(decisions.values("decision_uuid")[:1]),
    )


def _requests_at(circles, at):
    return _requests_for(circles).filter(effective_at__lte=at, recorded_at__lte=at, received_at__lte=at)


def _possibly_waiting(circles, at):
    # A candidate list only: departure and own-request checks may remove rows, never add a waiting row.
    return set(_requests_at(circles, at).filter(answer__isnull=True).order_by().values_list("circle_id", flat=True).distinct())


def _mark_departures(rows, at):
    # A request that closed because the person left the organisation reads as LEFT. Either the departure recorded it
    # (its answer's UUID is made from that ending), or it was still waiting when an earlier departure, from before
    # that was recorded, ended the membership it was made under: such a request can never be accepted.
    if not rows:
        return
    endings = {}
    for member, ending in models.OrganismMembershipTransition.objects.filter(
            membership__in={row["membership"] for row in rows}, resulting_state="ENDED", recorded_at__lte=at,
    ).values_list("membership", "event_uuid"):
        endings.setdefault(member, []).append(ending)
    gone = [row for row in rows if row["answer"] is None and row["membership"] in endings]
    if gone:
        with connection.cursor() as cursor:
            cursor.execute(
                """SELECT q.id FROM public.core_circlejoinrequest q WHERE q.id = ANY(%s)
                      AND public.c1b_period_at(q.membership_id,q.effective_at,q.recorded_at)
                          IS DISTINCT FROM public.c1b_period_at(q.membership_id,%s,%s)""",
                [[row["pk"] for row in gone], at, at])
            over = {key for key, in cursor.fetchall()}
        for row in gone:
            if row["pk"] in over:
                # Nothing in the record answers it: the page says that it stands open, and why nobody answers.
                row.update(answer="LEFT", standing=True)
    for row in rows:
        if row["answer"] == "WITHDRAWN" and any(
                row["answered_by"] == circle_commands.departure_answer(ending, row["request_uuid"])
                for ending in endings.get(row["membership"], ())):
            row["answer"] = "LEFT"


def _panel(actor, owner, at, circle):
    """Get the applications panel for the selected Circle.

    member_navigation calls this with the actor and
    organisation locked. Read the scope first. Return None
    if it is missing. Errors in that lookup propagate.

    Return the result of _records in a nested transaction.
    If that step raises DatabaseError or InterfaceError,
    return a dictionary with failed set to True and
    has_other taken from the scope.
    """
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
    """Build the applicant and Coordinator lists.

    Include requests effective, received and recorded by
    the given time. Omit withdrawals. Read decisions and
    names without applying that time limit to them.

    List the member's own requests newest first. Put open
    requests in pending and accepted or declined requests
    in history. Only a Circle Coordinator gets the whole
    Circle's waiting and answered lists, oldest first.
    Look up applicant names together. Use the current name
    from core_identityresolution, or "Member" if the link
    is severed or the name is missing or blank.

    Return these lists with the period as text, office,
    active, has_other and can_ask. The member can ask if
    the Circle is active, they are eligible and they have
    neither a place nor a pending request here.

    Every list is ordered by the request's recorded time,
    not the decision's. Other members get empty waiting and
    answered lists.
    """
    requests = _requests_at([scope.circle], at)
    waiting = []
    answered = []
    own = list(requests.filter(membership_id=scope.member).order_by("-recorded_at", "-pk").values(
        "pk", "membership", "request_uuid", "answer", "answered_by", "join_message", "answered_at",
    ))
    # One still waiting from before an earlier departure stays with the person who asked, to take back.
    _mark_departures(own, at)
    own = [row for row in own if row["answer"] != "WITHDRAWN"]
    if scope.office:
        waiting, answered = _coordinator_records([scope], at)[scope.circle]
    pending = [row for row in own if row["answer"] is None or row.get("standing")]
    taking = circle_requests.are_on(scope.circle, at)
    may_ask = scope.active and scope.eligible and not scope.seated and not pending
    return {
        "period": str(scope.period), "office": scope.office, "waiting": waiting, "answered": answered,
        "pending": pending, "history": [row for row in own if row not in pending],
        "can_ask": may_ask and taking, "off": not taking, "told_off": may_ask and not taking,
        "active": scope.active, "seated": scope.seated, "has_other": scope.has_other,
    }


def _coordinator_records(scopes, at):
    # Only an admitted Circle Coordinator's scope may contribute these lists.
    by_circle = {scope.circle: scope for scope in scopes if scope.office}
    groups = {circle: ([], []) for circle in by_circle}
    if not groups:
        return groups
    requests = _requests_at(by_circle, at)
    rows = list(requests.order_by("recorded_at", "pk").values(
        "pk", "circle_id", "membership", "request_uuid", "answer", "answered_by", "join_message", "recorded_at",
        "membership__identity_id",
    ))
    _mark_departures(rows, at)
    rows = [row for row in rows if row["answer"] != "WITHDRAWN"]
    names = {}
    if rows:
        people = {row["membership__identity_id"] for row in rows}
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT i.id, __APPLICANT__
                  FROM public.core_identity i
                  LEFT JOIN public.core_identityresolution r ON r.identity_id = i.id
                 WHERE i.id = ANY(%s)
            """.replace("__APPLICANT__", former_or_sql("i.id", "r.display_name")), [list(people)])
            names = dict(cursor.fetchall())
    for row in rows:
        circle = row.pop("circle_id")
        scope = by_circle[circle]
        if row["answer"] == "LEFT":
            row["join_message"] = None
        row["name"] = (names.get(row.pop("membership__identity_id")) or "").strip() or "Member"
        # Nobody is asked to answer their own request.
        if row["answer"] is None and row["membership"] == scope.member:
            continue
        waiting, answered = groups[circle]
        (waiting if row["answer"] is None else answered).append(row)
    return groups


def _ask(scope, args, message, reason_valid, at):
    """Handle a member's request to join this Circle.

    Look for the request UUID among this Circle's member
    requests. If found, return "replay" when membership,
    consent reference and message all match, even after
    an answer. Otherwise return "invalid" for that UUID.

    For a new request, return the first matching result.
    "closed" if the Circle is inactive, "ineligible" if
    the member is ineligible, "joined" if already seated,
    "waiting" if this membership has an open request, "off" if the
    Circle takes no requests now, or
    "reason" if the caller marked the reason invalid.

    Call circle_commands.request_place and return "sent"
    if it succeeds. A refusal from the command propagates.

    The consent reference is built here as
    "circle-application:" followed by the request UUID.
    """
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
    if not circle_requests.are_on(scope.circle, at):
        return "off"
    if not reason_valid:
        return "reason"
    circle_commands.request_place(**args, membership_uuid=scope.membership_uuid, consent=consent, join_message=message)
    return "sent"


def _answer(scope, args, actor, action, office, at):
    """Accept, decline or withdraw a request.

    For ACCEPT or DECLINE, return "lost" unless the actor
    holds the office on the form. WITHDRAWN needs no
    office. Return "invalid" for any other action.

    Raise NavigationUnavailable if the request is missing
    or the actor tries to withdraw another member's request.
    For an existing answer, return "replay" for the same
    action by the same person. Otherwise return
    "withdraw_late" for WITHDRAWN or "answered" for the
    other two actions.

    On an open request, an inactive Circle gives "closed"
    for ACCEPT or DECLINE. For ACCEPT, return "cannot_admit"
    unless the applicant is eligible, has no place and the
    membership period still matches the one at the request.

    Call admit for ACCEPT and answer_application for
    DECLINE or WITHDRAWN. Return the action on success.
    Refusals from those commands propagate.

    office is compared as text with the actor's Circle
    Coordinator office. The office check comes before the
    replay check, so a Coordinator who has lost office gets
    "lost" even for a repeat of their own decision.
    """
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
    """Handle one Circle application action in a transaction.

    Check admission under the actor and organisation locks.
    Failed admission or probation raises NavigationUnavailable.
    For SUSPENDED or RESTRICTED, return "lost" for ACCEPT
    or DECLINE and "ineligible" for anything else.

    For ACTIVE, raise NavigationUnavailable if _scope finds
    no unique match. Return "invalid" if the supplied period
    differs from the membership period as text.

    Use the anchor as the request UUID. Return the result
    of _ask for ASK or _answer for any other action.
    committee_refresh.atomic turns a recognised refresh
    failure into CircleAccessRefused(BUSY) only after the
    outer transaction has rolled back. Other errors pass
    through to the caller.

    Call it outside any enclosing atomic block (the page uses
    non_atomic_requests). Inside one, a refresh failure is
    not translated and the OperationalError propagates.
    """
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
            return _ask(scope, args, message, reason_valid, at)
        return _answer(scope, args, actor, action, office, at)
