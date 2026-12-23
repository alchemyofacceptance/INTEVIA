"""Show the signed-in member what an immediate voluntary departure will end."""

import logging
from uuid import uuid4

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.db import DatabaseError, InterfaceError, OperationalError, transaction
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.crypto import salted_hmac
from django.views.decorators.http import require_http_methods

from core import models
from core.cache import personal_response
from src.intevia.services import _record_names, education_taking_dates, member_navigation as navigation
from src.intevia.services import organism_coverage as coverage
from src.intevia.services import organism_membership_service as memberships
from src.intevia.services.clock import database_now
from src.intevia.services.organism_application_authority import ProductionApplicationAuthorityProvider
from src.intevia.services.organism_authority import S015Authority, S015AuthorityDenied
from src.intevia.services.organism_recovery import head_at, projected

log = logging.getLogger(__name__)
_SALT = "organisation.leave"
_WORD = "Type LEAVE in capitals to confirm. Nothing has changed."
_CHANGED = ("Something about your membership or offices changed while this page was open. "
            "Nothing has changed. Read the page again and confirm.")
_FAILURE = ("We could not record your leaving. Nothing has changed. Please try again, "
            "or ask an Organisation Coordinator.")
_OPEN = "We could not open this page. Nothing has changed. Please try again."
_COURSES = "We could not check your Course places. Nothing has changed. Please try again."
_ROSTER_CAUSE = "The effective essential roster could not be established."
_ROOT = "You cannot leave INTEVIA's own organisation from this page. Nothing has changed."
_STATE_CAUSE = "This organisation cannot use ordinary self-departure in its current state."
_CLOSED_CAUSE = "The organisation's dissolution boundary has passed. Check its closing record."
_NOT_THE_MEMBER_CAUSE = "Only the member may confirm leaving."
_COURSES_CAUSE = "We could not check your Course places."
_CHANGES = (
    "The membership period has changed", "Membership changed after receipt.",
    "An office changed after this request", "A later Circle office change is recorded.",
    "An office cannot be ended under this request.", "The essential roster is missing or changed",
    "The effective essential roster could not be established.", "Office coverage changed after receipt.",
    "Coverage changed while leaving.", "A later organisation or membership event prevents dissolution",
)


def office_name(code, circle=False):
    if code in ("COORDINATOR", "CIRCLE_COORDINATOR"):
        return "Circle Coordinator" if circle else "Organisation Coordinator"
    return _record_names.office_label(code)


def _warnings(name, alone, member_id, current, remaining, offices):
    if alone:
        return (f"No other member of {name} is active or on probation. When you leave, {name} will be closed. "
                "Its record is kept. This cannot be undone.")
    said = []
    if current.coordinators == {member_id} and remaining.coordinator_vacancy:
        said.append(f"You are {name}'s only Organisation Coordinator. When you leave, {name} will have no "
                    "Organisation Coordinator until its members appoint one. That vacancy will be recorded.")
    # The Coordinator's sentence rests on the vacancy alone: another holder whose standing is not
    # qualified still holds the office. Every other office this departure leaves short is added. Short
    # means fewer holders than the office needs, which may still be one or more: never say "vacant".
    lost = set(remaining.deficits) - set(current.deficits) - {("LIVING_ORGANISM", "COORDINATOR")}
    said.extend(
        f"There will be too few people to cover the office of {label} until someone is appointed. "
        "That will be recorded."
        for scope, code, label in dict.fromkeys(offices) if (scope, code) in lost
    )
    return " ".join(said)


def _unchecked(name):
    return (f"{name}'s record of its essential offices could not be checked, so you cannot leave from this "
            "page yet. Nothing has changed. Please tell an Organisation Coordinator, or INTEVIA if there is none.")


def _courses(member, at):
    rows = list(models.CourseEnrolment.objects.filter(
        membership=member, learner=member.identity_id,
        accepted_release__placement__introduced_in__curriculum__organisation=member.living_organism_id,
    ).order_by("pk").values_list("pk", "accepted_release__definition__course_name"))
    states = education_taking_dates.taking_states([key for key, _ in rows], at)
    return [(key, name) for (key, name), state in zip(rows, states, strict=True)
            if state.status not in ("ENDED", "WITHDRAWN")]


def _voting(owner, at):
    # The call for a vacant Board place opens only where voting is on at the ending (migration 0170).
    with transaction.get_connection().cursor() as cursor:
        cursor.execute("SELECT coalesce((public.cq_settings_at(%s,%s)->>'enabled')::boolean,false)", [owner, at])
        return cursor.fetchone()[0]


@transaction.atomic
def _read(request, org):
    actor, owner, at, state = navigation._admitted_scope(request.user, org)
    member = models.OrganismMembership.objects.select_related("living_organism").get(
        identity=actor, living_organism_id=owner)
    lo = member.living_organism
    organisation = navigation._organisation_name(org, owner, at)
    name = organisation["full_name"]
    if lo.platform_root:
        return {"organisation": organisation, "blocked": _ROOT, "cause": _STATE_CAUSE}
    if lo.state not in ("ACTIVE", "DORMANT", "RESTRICTED_CONTINUITY"):
        return {"organisation": organisation, "blocked": _closed(name), "cause": _STATE_CAUSE}
    if projected(head_at("default", lo, at, at), at) == "CLOSED":
        return {"organisation": organisation, "blocked": _closed(name), "cause": _CLOSED_CAUSE}
    # The service counts other active and probationary memberships at the same cut.
    with transaction.get_connection().cursor() as cursor:
        cursor.execute("""
            SELECT EXISTS (SELECT FROM public.core_organismmembership m
             WHERE m.living_organism_id=%s AND m.id<>%s AND
             public.s015_fold_effective_state('core_organismmembership',m.id,%s,%s)
                IN ('ACTIVE','PROBATIONARY'))
        """, [owner, member.pk, at, at])
        alone = not cursor.fetchone()[0]
    voting = _voting(owner, at)
    current = coverage.assess("default", lo, at, at)
    remaining = coverage.assess("default", lo, at, at, excluding=member.pk)
    roster = coverage.roster_at("default", lo, at, at)
    # The same two facts the leaving service refuses on, read at the same cut.
    # The service checks them only while another member remains; a last member's leaving closes the organisation.
    if not alone and (roster is None or roster.roster_version != remaining.version
                      or remaining.coordinator_result == "UNKNOWN"):
        return {"organisation": organisation, "blocked": _unchecked(name), "cause": _ROSTER_CAUSE}
    offices, heads = [], []
    trustee = False
    for seat in models.ContextualRoleAssignment.objects.filter(membership=member).select_related(
            "role_definition", "head_state_event", "circle").order_by("pk"):
        head = seat.head_state_event
        if head is None:
            raise memberships.S015MembershipEdgeRefused(
                "An office change starts after the requested date or lacks a head. Check the leaving date.")
        heads.append((seat.pk, head.pk))
        if head.resulting_state == "ENDED" or (not seat.circle_id and head.resulting_state == "PROPOSED"):
            continue
        role = seat.role_definition
        if role.kind == "BOARD_OFFICE" and role.code != "COORDINATOR" and not role.code.startswith("INTEVIA_"):
            trustee = True
        label = office_name(role.code, seat.circle_id is not None)
        if seat.circle_id is not None:
            full, short = _record_names.full_name_and_short_label(owner_id=owner, cut=at, circle=seat.circle)
            label += f" ({short if seat.circle.kind == 'GOVERNANCE' else full})"
        offices.append((role.scope, role.code, label))
    ended = models.CircleParticipationEnd.objects.filter(participation__membership=member,
                                                          effective_at__lte=at, recorded_at__lte=at)
    places = models.CircleParticipation.objects.filter(membership=member).exclude(
        pk__in=ended.values("participation_id")).select_related("circle").order_by("pk")
    circles = []
    for place in places:
        full, short = _record_names.full_name_and_short_label(owner_id=owner, cut=at, circle=place.circle)
        if place.circle.kind == "GOVERNANCE" and place.seat_id is not None:
            trustee = True
        circles.append((place.pk, short if place.circle.kind == "GOVERNANCE" else full))
    courses = _courses(member, at)
    warning = _warnings(name, alone, member.pk, current, remaining, offices)
    board_warning = ""
    if trustee and not alone and current.coordinators == {member.pk} and remaining.coordinator_vacancy:
        board_warning = "Your place on the Board will be vacant."
        if voting:
            board_warning += f" The call to fill it opens once {name} has an Organisation Coordinator again."
    facts = (member.membership_uuid, member.head_transition_id, state, lo.state, name, alone, heads,
             offices, circles, courses, warning, board_warning, roster.pk if roster else None, current.version,
             sorted(current.coordinators), current.deficits, remaining.deficits)
    return dict(organisation=organisation, member=member.membership_uuid, warning=warning, board_warning=board_warning,
                offices=[label for _, _, label in offices], circles=[label for _, label in circles],
                courses=[title for _, title in courses], cut=at,
                fingerprint=salted_hmac(_SALT, repr(facts), algorithm="sha256").hexdigest())


def _scope(request, org):
    actor = request.intevia_identity
    return salted_hmac(_SALT, repr((request.session.session_key, request.user.pk, actor.pk,
                                    actor.access_epoch, org)), algorithm="sha256").hexdigest()


def _page(request, org, facts, error=None, status=200):
    context = dict(facts, error=error, library_org=org)
    if "fingerprint" in facts:
        context["command"] = signing.dumps(
            [_scope(request, org), facts["fingerprint"], uuid4().hex], salt=_SALT)
    return render(request, "core/organisation_leave.html", context, status=status)


def _unavailable(request):
    log.warning("Leave organisation refused. No matching membership for the signed-in person.")
    return render(request, "core/organisation_unavailable.html", {"refused_submission": request.method == "POST"}, status=404)


def _submit(request, facts, key):
    service = memberships.OrganismMembershipService(
        authority=S015Authority(provider=ProductionApplicationAuthorityProvider()), clock=database_now)
    at = facts["cut"]
    service.leave_organism(memberships.LeaveOrganismCommand(
        credential=request.user, membership_uuid=facts["member"], reason_class="VOLUNTARY",
        confirmed=True, occurred_at=at, effective_at=at, request_reference="leave:" + key,
        idempotency_key=key))


def _completed(request, org, key):
    return models.OrganismMembershipTransition.objects.filter(
        membership__identity=request.intevia_identity, membership__living_organism__organism_id=org,
        resulting_state="ENDED", reason_class="VOLUNTARY", request_reference="leave:" + key,
        idempotency_key=key).first()


def _closed(name):
    return f"{name} is closing or closed, so there is nothing to leave. Nothing has changed."


def _blocked(request, org, facts):
    log.warning("Leave organisation refused. %s", facts["cause"])
    return _page(request, org, facts, facts["blocked"], 409)


def _refused(request, org, exc):
    log.warning("Leave organisation refused. %s", exc)
    cause = str(exc).removeprefix("Leaving was refused. ")
    if cause.startswith(_NOT_THE_MEMBER_CAUSE):
        return _unavailable(request)
    if cause.startswith(_COURSES_CAUSE):
        return _page(request, org, {}, _COURSES, 503)
    if cause.startswith(_CHANGES) or cause.startswith((_STATE_CAUSE, _CLOSED_CAUSE)):
        fresh = _read(request, org)
        if fresh.get("blocked"):
            return _blocked(request, org, fresh)
        if cause.startswith((_STATE_CAUSE, _CLOSED_CAUSE)):
            return _page(request, org, {}, _closed(fresh["organisation"]["full_name"]), 409)
        return _page(request, org, fresh, _CHANGED, 409)
    return _page(request, org, {}, _FAILURE, 409)


def _success(request, facts, event):
    if not event:
        log.error("Leave organisation returned without a readable ending.")
        messages.warning(request, "We could not confirm the result. Check your organisations before trying again.")
    else:
        name = facts["organisation"]["full_name"]
        stamp = timezone.localtime(event.recorded_at)
        notice = f"You have left {name}. Recorded {stamp.day} {stamp:%B %Y, %H:%M}."
        try:
            with transaction.atomic():
                closed = models.LivingOrganismEvent.objects.filter(
                    living_organism__organism_id=facts["organisation"]["organism_uuid"], action="DISSOLVE",
                    evidence_reference=f"membership-ending:{event.event_uuid}").exists()
        except (DatabaseError, InterfaceError) as exc:
            # The departure is confirmed. Only the closing clause is left out.
            log.error("Leaving recorded; whether the organisation closed could not be read. %s", type(exc).__name__)
            closed = False
        if closed:
            notice += f" {name} is now closed."
        messages.success(request, notice)
    return redirect("shell")


def _answer_after_submit(request, org, facts, key, otherwise, entered=True):
    # A press with this key may have committed, in this request or in an earlier one. Look for
    # the finished departure before any other answer, so no page says nothing changed after it.
    if key:
        try:
            event = _completed(request, org, key)
        except (DatabaseError, InterfaceError) as exc:
            log.error("Leaving receipt unavailable. %s", type(exc).__name__)
            return _success(request, facts, None)
        if event and (not entered or "organisation" not in facts):
            # A repeat that arrived after its own first press finished: that press already said so.
            return redirect("shell")
        if event:
            return _success(request, facts, event)
    return otherwise()


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD", "POST"])
def leave(request, org):
    post = request.method == "POST"
    if post and (request.FILES or set(request.POST) - {"word", "command", "csrfmiddlewaretoken"}):
        return _unavailable(request)
    key = entered = None
    facts = {}
    if post and len(request.POST.getlist("command")) == 1:
        try:
            binding, fingerprint, key = signing.loads(request.POST["command"], salt=_SALT)
        except (signing.BadSignature, ValueError, TypeError):
            log.warning("Leave organisation refused. Invalid confirmation.")
            key = None
        else:
            if binding != _scope(request, org):
                return _unavailable(request)
    if key:
        try:
            if _completed(request, org, key):
                return redirect("shell")
        except (DatabaseError, InterfaceError) as exc:
            # This key may already have recorded the departure. Never say nothing changed.
            log.error("Leaving receipt unavailable before submission. %s", type(exc).__name__)
            return _success(request, facts, None)

    def answer(otherwise):
        # Every answer to a press that carries a valid key looks for that key's own departure first:
        # an earlier press with the same key may have been recorded while this one was being read.
        return _answer_after_submit(request, org, facts, key, otherwise, entered=bool(entered))

    try:
        facts = _read(request, org)
        if facts.get("blocked"):
            return answer(lambda: _blocked(request, org, facts))
        if not post:
            return _page(request, org, facts)
        if request.POST.getlist("word") != ["LEAVE"]:
            log.warning("Leave organisation refused. Confirmation word did not match.")
            return answer(lambda: _page(request, org, facts, _WORD, 400))
        if not key or fingerprint != facts["fingerprint"]:
            log.warning("Leave organisation refused. Confirmation missing or reviewed facts changed.")
            return answer(lambda: _page(request, org, facts, _CHANGED, 409))
        entered = key
        try:
            _submit(request, facts, key)
        except (memberships.S015MembershipCommandError, S015AuthorityDenied) as exc:
            return answer(lambda: _refused(request, org, exc))
    except navigation.NavigationUnavailable:
        # Membership was lost. This same key's own first press may have just recorded it, so look once more.
        return answer(lambda: _unavailable(request))
    except education_taking_dates.UnclearTaking as exc:
        log.warning("Leave organisation refused. %s", exc)
        return answer(lambda: _page(request, org, {}, _COURSES, 503))
    except memberships.S015MembershipCommandError as exc:
        log.warning("Leave organisation refused. %s", exc)
        return answer(lambda: _page(request, org, {}, _FAILURE if post else _OPEN, 409))
    except Exception as exc:
        # Unknown driver and intake errors can contain private parameters.
        log.error("Leave organisation failed. %s", type(exc).__name__)
        if entered and isinstance(exc, (OperationalError, InterfaceError)):
            # The connection was lost while the command was being recorded. If the departure
            # cannot be seen, the result is not known, so the page must not say nothing changed.
            return answer(lambda: _success(request, facts, None))
        return answer(lambda: _page(request, org, {}, _FAILURE if post else _OPEN, 503))

    # The command returned. A missing receipt must never say nothing changed.
    return answer(lambda: _success(request, facts, None))
