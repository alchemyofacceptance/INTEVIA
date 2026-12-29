"""The Chair's own relinquishment of this exact office appointment."""
from uuid import UUID, uuid4

from django.contrib.auth.decorators import login_required
from django.core import signing
from django.db import DatabaseError, transaction
from django.http import HttpResponseNotFound
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from core import models, one_press
from core.cache import personal_response
from core.ui_views import is_prefetch
from src.intevia.services import discussion, member_navigation, organism_role_service as roles
from src.intevia.services.clock import database_now
from src.intevia.services.command_intake import IntakeAdmissionTechnicalFailure
from src.intevia.services.organism_application_authority import ProductionApplicationAuthorityProvider
from src.intevia.services.organism_authority import S015Authority, S015AuthorityError
from src.intevia.services.organism_command_support import S015CommandSubstrateError

SALT = "chair-appointment-step-down"
PREFIX = "chair-step-down:"
STALE = "This appointment has changed since you opened the page. Nothing was ended by this request."
UNCERTAIN = "We could not confirm that the appointment ended. Read the office record before trying again."
SETTLED = "Your appointment as Chair has ended. Your trustee seat and membership have not been ended by this request."


def _scope(credential, org, office):
    """Admit the organisation reader and resolve only the current Chair definition."""
    actor, owner, cut, state = member_navigation._admitted_scope(credential, org)
    if state != "ACTIVE":
        raise member_navigation.NavigationUnavailable()
    role = models.OrganismRoleDefinition.objects.filter(
        living_organism_id=owner, role_uuid=office, kind="BOARD_OFFICE", scope="LIVING_ORGANISM",
        code="CHAIR", active=True, effective_at__lte=cut, received_at__lte=cut, recorded_at__lte=cut,
    ).first()
    if role is None:
        raise member_navigation.NavigationUnavailable()
    return actor, owner, cut


def _own(credential, org, office):
    with transaction.atomic():
        actor, owner, cut = _scope(credential, org, office)
        appointments = discussion._rows("""
            SELECT a.assignment_uuid AS appointment, e.event_uuid AS head
            FROM public.core_contextualroleassignment a
            JOIN public.core_organismroledefinition d ON d.id=a.role_definition_id
            JOIN public.core_organismmembership m ON m.id=a.membership_id
            JOIN public.core_contextualroleassignmentstateevent e ON e.id=a.head_state_event_id
            WHERE m.living_organism_id=%s AND m.identity_id=%s AND d.living_organism_id=m.living_organism_id
              AND d.code='CHAIR' AND d.kind='BOARD_OFFICE' AND d.scope='LIVING_ORGANISM'
              AND a.circle_id IS NULL AND public.elect_office_effective(a.id,%s,%s)
            ORDER BY a.assignment_uuid
        """, [owner, actor.pk, cut, cut])
        return actor, member_navigation._organisation_name(org, owner, cut), appointments


def offers(credential, org, office):
    """Only an admitted current holder receives the step-down link."""
    try:
        _, _, held = _own(credential, org, office)
    except (member_navigation.NavigationUnavailable, DatabaseError):
        return []
    return [reverse("chair_step_down", args=(org, office, row["appointment"])) for row in held]


def _token(actor, org, office, appointment, head):
    return signing.dumps({"actor": actor.pk, "epoch": actor.access_epoch, "org": str(org), "office": str(office),
                          "appointment": str(appointment), "head": str(head), "key": uuid4().hex}, salt=SALT)


def _checked(request, actor, org, office, appointment):
    try:
        values = request.POST.getlist("command")
        if len(values) != 1:
            return None
        token = signing.loads(values[0], salt=SALT)
        if (token["actor"], token["epoch"], token["org"], token["office"], token["appointment"]) != (
                actor.pk, actor.access_epoch, str(org), str(office), str(appointment)):
            return None
        UUID(token["head"])
        UUID(token["key"])
        return token
    except (signing.BadSignature, KeyError, ValueError, TypeError):
        return None


def _recorded(actor, org, appointment, token):
    return models.ContextualRoleAssignmentStateEvent.objects.filter(
        assignment__assignment_uuid=appointment, assignment__membership__living_organism__organism_id=org,
        assignment__membership__identity=actor, action="END", resulting_state="ENDED",
        request_reference=PREFIX + token["head"], idempotency_key=token["key"],
    ).values_list("effective_at", flat=True).first()


def _end(credential, appointment, token):
    # Existing office END, not a seat departure. The holder's authority and exact
    # appointment head are rechecked inside the writer's registered organisation lock.
    at = database_now()
    service = roles.OrganismRoleService(authority=S015Authority(provider=ProductionApplicationAuthorityProvider()),
                                        clock=database_now)
    service.transition_assignment(roles.TransitionAssignmentCommand(
        credential=credential, assignment_uuid=appointment, action="END", resulting_state="ENDED",
        request_reference=PREFIX + token["head"], idempotency_key=token["key"], occurred_at=at, effective_at=at))


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD", "POST"])
def step_down(request, org, office, appointment):
    posting = request.method == "POST"
    try:
        actor, organisation, held = _own(request.user, org, office)
    except (member_navigation.NavigationUnavailable, DatabaseError):
        return HttpResponseNotFound("This appointment is unavailable.")
    selected = next((row for row in held if row["appointment"] == appointment), None)
    context = {"organisation": organisation, "office_url": reverse("office_page", args=(org, office)),
               "library_org": org, "offices_url": reverse("board_offices", args=(org,))}
    if not posting:
        if selected is None:
            return HttpResponseNotFound("This appointment is unavailable.")
        context["command"] = _token(actor, org, office, appointment, selected["head"])
        return render(request, "core/chair_step_down.html", context)
    token = _checked(request, actor, org, office, appointment)
    if token is None or is_prefetch(request):
        return HttpResponseNotFound("This appointment is unavailable.")
    try:
        with one_press.hold(PREFIX + str(appointment)):
            recorded = _recorded(actor, org, appointment, token)
            if recorded is None:
                # Re-read after the one-press lock, not merely what the GET offered.
                _, _, held = _own(request.user, org, office)
                selected = next((row for row in held if row["appointment"] == appointment), None)
                if selected is None or str(selected["head"]) != token["head"]:
                    return render(request, "core/chair_step_down.html", context | {"problem": STALE}, status=409)
                _end(request.user, appointment, token)
                recorded = _recorded(actor, org, appointment, token)
            if recorded is not None:
                return render(request, "core/chair_step_down.html", context | {"settled": SETTLED, "ended_at": recorded})
    except (roles.S015AssignmentCommandError, S015AuthorityError, S015CommandSubstrateError,
            member_navigation.NavigationUnavailable, IntakeAdmissionTechnicalFailure, one_press.Taken, DatabaseError):
        # A failed reply is not evidence that a command did not record. The office is the read-back.
        pass
    return render(request, "core/chair_step_down.html", context | {"problem": UNCERTAIN}, status=409)
