"""One member's offer to restore the organisation's Coordinator."""
import logging
from contextlib import contextmanager
from datetime import timedelta
from uuid import uuid4

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.db import connection, transaction
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from core import models
from core.accounts.second_step import coordinator_rule
from core.cache import personal_response
from core.organisation_leave import _scope
from src.intevia.services import member_navigation as navigation
from src.intevia.services import organism_coverage as coverage
from src.intevia.services import organism_office_consent_service as consent
from src.intevia.services import organism_recovery as recovery
from src.intevia.services import organism_role_service as roles
from src.intevia.services.clock import database_now
from src.intevia.services.cq_voting_state import voting_enabled
from src.intevia.services.organism_application_authority import ProductionApplicationAuthorityProvider
from src.intevia.services.organism_authority import S015Authority

log = logging.getLogger(__name__)
_SALT = "organisation.coordinator.volunteer"
# The vote that confirms a volunteer's appointment is not built yet (C1-1495).
# Its sentence returns here, and only here, when that vote exists. Empty shows nothing.
CONFIRMATION = ""
# What the page showed holds more than the time: the member's own standing, the office and the voting setting.
_SHOWN_CHANGED = "Something this page showed changed while it was open."
_CHANGED = _SHOWN_CHANGED + " Your offer was not recorded. Read the page again."
_FAILURE = "We could not record this. Nothing has changed. Please try again."
_INACTIVE = "Only active members can volunteer. Nothing has changed."
# True whoever is volunteering: the offer in progress may be this member's own first press.
_BUSY = "An offer to volunteer is being recorded at this moment. Look at the organisation's page in a minute."
# "Nothing has changed" is kept for an act that recorded nothing. Once this press's offer is on
# the record, every answer says so instead.
_NOT_APPOINTED = "You were not appointed."
_AGAIN = "You can volunteer again."


class _OfferInProgress(Exception):
    pass


def period(lo, at):
    """Describe the organisation's recovery period at an instant.

    Read the governed head as known at that instant and project
    its state at that same instant. The projection applies the
    same half-open windows even before a late worker appends the
    event that ends one: a window includes its start and excludes
    its end.

    Return an empty dict for INTEVIA's own organisation, for an
    organisation with no head, and for one that is neither in a
    recovery episode nor closed. A K2_DEACTIVATE head whose
    opening event was not found also returns an empty dict until
    it is closed.

    While an episode is open, return four values. episode is the
    UUID, as text, of the event that opened it. since is when
    that event took effect. dormant is True in the second window
    and False in the first. deadline is the end of the window the
    organisation is in.

    The first window ends at the head's deadline. The second ends
    one recovery duration (720 hours) after that. A K2_DEACTIVATE
    head already carries the second end as its own deadline.

    Once the projected state is CLOSED, return closed alone: the
    end of the second window when the opening event is known,
    otherwise the time the head read took effect.

    Write nothing. Read and comparison errors propagate.
    """
    if lo.platform_root:
        return {}
    head = recovery.head_at("default", lo, at, at)
    state = recovery.projected(head, at)
    origin = recovery.episode_origin(head)
    if origin:
        second_end = (head.deadline if head.action == "K2_DEACTIVATE" else
                      head.deadline + recovery.duration(lo, 2, head.deadline))
        if state == "CLOSED":
            return {"closed": second_end}
        dormant = state == "DORMANT"
        return dict(episode=str(origin.event_uuid), since=origin.effective_at, dormant=dormant,
                    deadline=second_end if dormant else head.deadline)
    if state == "CLOSED":
        return {"closed": head.effective_at}
    return {}


def vacancy_notice(lo, name, at):
    if period(lo, at).get("episode"):
        return {"coordinator_vacancy": f"{name} has no Organisation Coordinator"}
    return {}


def home_offers(request):
    """List only live vacancies, with a fresh admission per candidate before naming it."""
    from django.urls import reverse
    from src.intevia.services.organism_membership_service import OrganismMembershipReader

    person = getattr(request, "intevia_identity", None)
    if not getattr(person, "pk", None):
        return [], False
    items = []
    failed = False
    try:
        with transaction.atomic():
            own = OrganismMembershipReader().list_own_memberships(person)
            candidates = list(models.LivingOrganism.objects.filter(
                organism_id__in=[row.organism_id for row in own], platform_root=False,
                state__in=["RESTRICTED_CONTINUITY", "DORMANT"]).order_by("organism_id")
                .values_list("organism_id", flat=True))
    except Exception as exc:
        log.error("Home could not check Coordinator vacancies. %s", type(exc).__name__)
        return [], True
    for org in candidates:
        try:
            with transaction.atomic():
                actor, owner, at, _ = navigation._admitted_scope(request.user, org)
                if actor.pk != person.pk:
                    raise navigation.NavigationUnavailable()
                lo = models.LivingOrganism.objects.get(pk=owner)
                if period(lo, at).get("episode") and coverage.assess("default", lo, at, at).coordinator_vacancy:
                    name = navigation._organisation_name(org, owner, at)["full_name"]
                    items.append({"name": name, "url": reverse("organisation_recovery", args=[org])})
        except navigation.NavigationUnavailable:
            log.warning("Home withheld a Coordinator vacancy. Membership no longer available.")
        except Exception as exc:
            log.error("Home could not read a Coordinator vacancy. %s", type(exc).__name__)
            failed = True
    return sorted(items, key=lambda item: item["name"].casefold()), failed


def restored_notice(lo, at):
    """Describe a Coordinator restored by volunteering in the last 14 days.

    Look at the organisation's K2_RESTORED events that took effect
    later than 14 days before the instant and no later than it,
    and were recorded no later than it. Follow each to its own
    coverage assessment, and the assessment to the ASSIGN event
    of an organisation-level Coordinator office that the member
    entered for themself. Take the latest event that leads there.
    A restoration made any other way is passed over; an earlier
    self-appointment in the window can then be the one described.

    The organisation's current head is not consulted. The notice
    is still returned if the place has since become vacant again.

    Return an empty dict when no such event is found. Otherwise
    return two values. restoration is one sentence naming the
    member and the local date the restoration took effect. The
    name is the member's display name, or "A member" when it is
    missing, blank or severed. confirmation is the module's
    CONFIRMATION words when voting was enabled for the
    organisation at that time, otherwise an empty string. Those
    words are themselves empty on this version.

    Write nothing. SQL errors propagate.
    """
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT n.display_name, r.effective_at
              FROM public.core_livingorganismevent r
              JOIN public.core_essentialcoveragecase c ON c.living_organism_id=r.living_organism_id
              JOIN public.core_coverageassessment v ON v.case_id=c.id
                AND r.evidence_reference='coverage-assessment:'||v.event_uuid
              JOIN public.core_contextualroleassignmentstateevent a
                ON v.evidence_reference='office:'||a.event_uuid AND a.action='ASSIGN'
              JOIN public.core_contextualroleassignment s ON s.id=a.assignment_id AND s.circle_id IS NULL
              JOIN public.core_organismroledefinition d ON d.id=s.role_definition_id
                AND d.living_organism_id=r.living_organism_id AND d.scope='LIVING_ORGANISM' AND d.code='COORDINATOR'
              JOIN public.core_organismmembership m ON m.id=s.membership_id
                AND m.living_organism_id=r.living_organism_id AND m.identity_id=a.enterer_identity_id
              LEFT JOIN public.core_identityresolution n ON n.identity_id=m.identity_id
                AND NOT EXISTS (SELECT FROM public.core_identityresolutionsevered z WHERE z.identity_id=m.identity_id)
             WHERE r.living_organism_id=%s AND r.action='K2_RESTORED'
               AND r.effective_at>%s AND r.effective_at<=%s AND r.recorded_at<=%s
             ORDER BY r.sequence DESC LIMIT 1
        """, [lo.pk, at - timedelta(days=14), at, at])
        row = cursor.fetchone()
    if not row:
        return {}
    display, effective = row
    person = (display or "").strip() or "A member"
    stamp = timezone.localtime(effective)
    return {"restoration": f"{person} volunteered and became Organisation Coordinator on {stamp.day} {stamp:%B %Y}.",
            "confirmation": CONFIRMATION if voting_enabled("default", lo.pk, effective, at) else ""}


def _holders(members):
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT n.display_name FROM public.core_organismmembership m
            LEFT JOIN public.core_identityresolution n ON n.identity_id=m.identity_id
                AND NOT EXISTS (SELECT FROM public.core_identityresolutionsevered z
                                WHERE z.identity_id=m.identity_id)
            WHERE m.id=ANY(%s) ORDER BY m.id
        """, [list(members)])
        return [(name or "").strip() or "A member" for name, in cursor.fetchall()]


@transaction.atomic
def _read(request, org):
    actor, owner, at, state = navigation._admitted_scope(request.user, org)
    member = models.OrganismMembership.objects.select_related("living_organism").get(
        identity=actor, living_organism_id=owner)
    lo = member.living_organism
    if lo.platform_root:
        raise navigation.NavigationUnavailable()
    organisation = navigation._organisation_name(org, owner, at)
    facts = dict(organisation=organisation, active=state == "ACTIVE", **period(lo, at))
    if facts.get("closed"):
        return facts
    seats = coverage.assess("default", lo, at, at)
    if seats.coordinators:
        return dict(facts, holders=_holders(seats.coordinators), own=member.pk in seats.coordinators)
    if not seats.coordinator_vacancy or not facts.get("episode"):
        raise navigation.NavigationUnavailable()
    role = models.OrganismRoleDefinition.objects.get(
        living_organism=lo, scope="LIVING_ORGANISM", code="COORDINATOR", active=True)
    vote = voting_enabled("default", owner, at, at)
    return dict(facts, confirmation=CONFIRMATION if vote else "", member=member.membership_uuid,
                role=role.role_uuid, reviewed=[str(member.membership_uuid), member.head_transition_id,
                    str(role.role_uuid), facts["episode"], facts["deadline"].isoformat(), vote])


@contextmanager
def _one_offer(org):
    # Command admission requires independent top-level commits. Keep competing
    # web offers out from the fresh read until both calls have returned.
    key = "organisation-recovery:" + str(org)
    # Try once and answer. Waiting here would hold a web worker for each member who presses.
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_lock(hashtextextended(%s,0))", [key])
        held = cursor.fetchone()[0]
    if not held:
        raise _OfferInProgress()
    try:
        yield
    finally:
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_unlock(hashtextextended(%s,0))", [key])
                if not cursor.fetchone()[0]:
                    raise RuntimeError("Coordinator offer lock lost")
        except Exception:
            connection.close()
            log.error("Coordinator offer lock release failed. Connection closed.")


def _event(request, org, key, action):
    return models.ContextualRoleAssignmentStateEvent.objects.filter(
        assignment__membership__identity=request.intevia_identity,
        assignment__membership__living_organism__organism_id=org,
        request_reference="volunteer:" + key + ":" + action,
        action=action, idempotency_key=key + ":" + action).select_related("assignment").first()


def _command(request, key, step):
    at = database_now()
    return dict(credential=request.user, occurred_at=at, effective_at=at,
                request_reference="volunteer:" + key + ":" + step, idempotency_key=key + ":" + step)


def _appoint(request, facts, key):
    authority = S015Authority(provider=ProductionApplicationAuthorityProvider())
    service = roles.OrganismRoleService(authority=authority, clock=database_now)
    offer = service.propose_assignment(roles.ProposeAssignmentCommand(
        **_command(request, key, "PROPOSE"), membership_uuid=facts["member"],
        role_definition_uuid=facts["role"], effective_until_state="NOT_ESTABLISHED", effective_until=None))
    service.transition_assignment(roles.TransitionAssignmentCommand(
        **_command(request, key, "ASSIGN"), assignment_uuid=offer.assignment_uuid, action="ASSIGN",
        resulting_state="ACTIVE", effective_until_state="NONE", effective_until=None))


def _withdraw(request, org, key):
    proposal = _event(request, org, key, "PROPOSE")
    if proposal and proposal.assignment.state == "PROPOSED":
        authority = S015Authority(provider=ProductionApplicationAuthorityProvider())
        service = consent.OfficeAppointmentConsentService(authority=authority, clock=database_now)
        service.record_office_consent(consent.RecordOfficeConsentCommand(
            **_command(request, key, "WITHDRAW"), assignment_uuid=proposal.assignment.assignment_uuid,
            proposal_event_uuid=proposal.event_uuid, action="WITHDRAW"))


def _trace(request, org, key):
    proposal = _event(request, org, key, "PROPOSE")
    if not proposal:
        return ""
    withdrawn = models.OfficeAppointmentConsent.objects.filter(
        assignment=proposal.assignment, proposal_event=proposal, action="WITHDRAW").exists()
    return (f"{_NOT_APPOINTED} Your offer and its withdrawal are on the record." if withdrawn
            else f"{_NOT_APPOINTED} Your offer is on the record.")


def _page(request, org, facts, error=None, status=200):
    name = facts.get("organisation", {}).get("full_name")
    title = "Organisation Coordinator"
    command = two_factor = None
    if facts.get("holders"):
        title = f"{name} has an Organisation Coordinator"
    elif facts.get("reviewed"):
        title = f"{name} needs an Organisation Coordinator"
        if facts["active"] and coordinator_rule.met(request.intevia_identity):
            command = signing.dumps([_scope(request, org), facts["reviewed"], uuid4().hex], salt=_SALT)
        elif facts["active"]:
            # No offer is made here. Set-up returns to this page, where the offer is still open.
            two_factor = dict(message=coordinator_rule.BEFORE_VOLUNTEERING, effect=coordinator_rule.COMES_BACK,
                              url=coordinator_rule.set_up_address(request.path), label=coordinator_rule.SET_UP)
    return render(request, "core/organisation_recovery.html",
                  dict(facts, title=title, command=command, two_factor=two_factor, error=error, library_org=org),
                  status=status)


def _respond(request, org, facts, *, offer=False, reviewed=None, trace=""):
    if facts.get("closed"):
        end = timezone.localtime(facts["closed"])
        name = facts["organisation"]["full_name"]
        log.warning("Volunteer refused. The organisation has closed.")
        return _page(request, org, facts, f"{name} closed on {end.day} {end:%B %Y}, so an Organisation Coordinator "
                     "can no longer be appointed. Its record is kept." + (" " + trace if trace else ""), 409)
    if facts.get("holders"):
        if offer and not facts["own"]:
            log.warning("Volunteer refused. The office has been filled.")
            return _page(request, org, facts, f'{facts["holders"][0]} has just become Organisation Coordinator' + (
                f". {trace}" if trace else ", so your offer was not needed. Nothing has changed for you."), 409)
        return _page(request, org, facts)
    if not facts["active"]:
        log.warning("Volunteer refused. Membership is not active.")
        return _page(request, org, facts,
                     f"Only active members can volunteer. {trace}" if trace else _INACTIVE, 403)
    if not offer:
        return _page(request, org, facts)
    if reviewed != facts["reviewed"]:
        log.warning("Volunteer refused. The period, the member's standing, the office or the voting setting changed.")
        return _page(request, org, facts,
                     f"{_SHOWN_CHANGED} {trace} Read the page again. {_AGAIN}" if trace else _CHANGED, 409)
    return None


class _OfferLeftStanding(Exception):
    pass


def _report(exc):
    refusal = getattr(exc, "refusal_code", None)
    log.warning("Coordinator offer failed. %s %s", type(exc).__name__, getattr(refusal, "value", ""))


def _submit(request, org, reviewed, key):
    facts = _read(request, org)
    if _event(request, org, key, "ASSIGN"):
        return redirect("organisation_home", org=org)
    # A repeat of a press whose offer was recorded and then refused carries that offer's key.
    refused = _respond(request, org, facts, offer=True, reviewed=reviewed, trace=_trace(request, org, key))
    if refused is not None:
        return refused
    if not coordinator_rule.met(request.intevia_identity):
        # Before the first command: nothing is proposed, so nothing is recorded.
        log.warning("Volunteer refused. Two-factor authentication is not on.")
        return _page(request, org, facts, coordinator_rule.VOLUNTEER_REFUSED, 403)
    try:
        _appoint(request, facts, key)
    except Exception as exc:
        _report(exc)
        if not _event(request, org, key, "ASSIGN"):
            uncleaned = None
            try:
                _withdraw(request, org, key)
            except Exception as failure:
                # Past the final deadline the cleanup is refused too. The fresh read still tells the truth.
                log.error("Coordinator offer cleanup failed. %s %s", type(failure).__name__,
                          getattr(getattr(failure, "refusal_code", None), "value", ""))
                uncleaned = failure
            try:
                fresh = _read(request, org)
            except navigation.NavigationUnavailable:
                if uncleaned is None:
                    raise
                # An offer may still stand. An ordinary "unavailable" page would hide it: the result is not known.
                log.error("Coordinator offer left standing and the page can no longer be read.")
                raise _OfferLeftStanding() from uncleaned
            if uncleaned is not None and not fresh.get("closed"):
                # An offer may still stand and the organisation is not closed: the result is not established.
                raise uncleaned
            trace = _trace(request, org, key)
            return (_respond(request, org, fresh, offer=True, reviewed=reviewed, trace=trace)
                    or _page(request, org, fresh, f"{trace} {_AGAIN}" if trace else _FAILURE, 409))
    event = _event(request, org, key, "ASSIGN")
    stamp = timezone.localtime(event.recorded_at)
    name = facts["organisation"]["full_name"]
    messages.success(request, f"You are now {name}'s Organisation Coordinator. Recorded {stamp.day} {stamp:%B %Y, %H:%M}.")
    return redirect("organisation_home", org=org)


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD", "POST"])
def coordinator(request, org):
    post = request.method == "POST"
    try:
        if not post:
            return _respond(request, org, _read(request, org))
        if request.FILES or set(request.POST) - {"command", "csrfmiddlewaretoken"} or len(request.POST.getlist("command")) != 1:
            raise navigation.NavigationUnavailable()
        try:
            binding, reviewed, key = signing.loads(request.POST["command"], salt=_SALT)
        except (signing.BadSignature, ValueError, TypeError):
            raise navigation.NavigationUnavailable() from None
        if binding != _scope(request, org):
            raise navigation.NavigationUnavailable()
        try:
            with _one_offer(org):
                return _submit(request, org, reviewed, key)
        except _OfferInProgress:
            log.warning("Volunteer refused. An offer for this organisation is in progress; it may be this member's own.")
            fresh = _read(request, org)
            return (_respond(request, org, fresh, offer=True, reviewed=reviewed, trace=_trace(request, org, key))
                    or _page(request, org, fresh, _BUSY, 409))
    except navigation.NavigationUnavailable:
        log.warning("Coordinator page refused. Scope, signed offer or membership unavailable.")
        return render(request, "core/organisation_unavailable.html", {"refused_submission": post}, status=404)
    except Exception as exc:
        _report(exc)
        error = ("We could not confirm the result. Check the organisation's page before trying again."
                 if post else "We could not open this page. Please try again.")
        return _page(request, org, {}, error, 503)
