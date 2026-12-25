"""Confirm a live holder's action and report only a matching committed decision."""

from core import application_actions as actions
from core import application_case as review
from core import application_entry as entry
from core import application_office as office
from core.cache import personal_response
from core.models import (
    ApplicationDecision,
    ApplicationEngagement,
    ApplicationLineageEvent,
)
from django.db import DatabaseError, InterfaceError
from django.shortcuts import render
from django.views.decorators.http import require_http_methods
from src.intevia.services import organism_application_reads as reads


def _pin(org, case):
    now = actions.database_now()
    return ApplicationEngagement.objects.filter(
        application__living_organism__organism_id=org, application__application_uuid=case,
        effective_at__lte=now, recorded_at__lte=now,
    ).order_by("-engagement_ordinal").values_list("engagement_reference", flat=True).first()


def _recorded(request, org, case, outcome):
    person = request.intevia_identity
    decisions = ApplicationDecision.objects.filter(
        application__application_uuid=case, application__living_organism__organism_id=org,
        responsible_coordinator=person, outcome=outcome, route="LO_CSA", recorded_at__isnull=False,
    ).exclude(application__applicant=person)
    if outcome == "ACCEPT":
        decisions = decisions.filter(membership_effect__recorded_at__isnull=False,
                                     membership_effect__transition__resulting_state="ACTIVE")
    match = decisions.values_list("decision_uuid", "assignment_reference__assignment_uuid").first()
    if not match:
        return False
    decision, claim = match
    key = actions.confirmed(request, outcome, org, case, claim)
    return bool(key and ApplicationLineageEvent.objects.filter(
        application_lineage__application__application_uuid=case, action="DECIDE_APPLICATION",
        idempotency_key=key, request_reference="application:" + key,
        evidence_reference="application-decision:" + str(decision), recorded_at__isnull=False,
    ).exists())


def _receipt(request, org, case, outcome, source):
    if request.method != "POST" or not _recorded(request, org, case, outcome):
        return None
    name = office.org_name(org)
    source._coordinator_settings(org, request.intevia_identity)
    accepted = outcome == "ACCEPT"
    text = "You accepted the application." if accepted else "You declined the application."
    return actions.message(request, "Applications to join", office.parents(org, name)[:1], text,
                           "Back to applications", office.queue_url(org),
                           kind="success" if accepted else "warning", status=200)


def _stale(request, org, name="Organisation"):
    return actions.message(request, "Application to join", office.parents(org, name),
                           "This application is no longer waiting for your decision.",
                           "Back to applications", office.queue_url(org))


def _decide(request, org, case, outcome):
    status = entry.access_status(request)
    if status != 200:
        return entry.access_card(request, status)
    source = office.reader()
    person = request.intevia_identity
    accepted = outcome == "ACCEPT"
    verb = "accepted" if accepted else "declined"
    try:
        source._coordinator_settings(org, person)
        try:
            row = review.live(source, org, person, case)
        except reads.S015ApplicationNotFound:
            return _receipt(request, org, case, outcome, source) or _stale(request, org, review.known(org))
        if row.status != "CLAIMED" or not row.held_by_me or not row.due_at:
            return _stale(request, org, review.known(org))
        pin = _pin(org, case)
        if not pin:
            return _stale(request, org, review.known(org))
        name = office.org_name(org)
        source._coordinator_settings(org, person)
    except reads.S015ApplicationRefused:
        return office.denied(request)
    except (DatabaseError, InterfaceError) as exc:
        return office.failure(request, org, exc)
    parents = office.parents(org, name)
    if request.method != "POST":
        return render(request, "core/application_confirm.html", {
            "heading": "Accept this application?" if accepted else "Decline this application?",
            "crumb": "Application to join", "ancestors": parents,
            "intent": actions.intent(request, outcome, org, case, pin),
            "explanation": (f"The applicant will become a member of {name}." if accepted else
                            "The applicant will be told that their application was declined."),
            "submit": "Accept application" if accepted else "Decline application",
            "cancel": review.case_url(org, case),
        })
    key = actions.confirmed(request, outcome, org, case, pin)
    if not key:
        return actions.message(request, "Application to join", parents, actions.INVALID,
                               "Open a fresh form", request.path)
    refused = False
    try:
        command = actions.service.DecideApplicationCommand(**actions.command_fields(request, key),
                                                          application_uuid=case, outcome=outcome)
        actions.gateway().decide_application(command)
    except actions.REFUSALS as exc:
        actions.log.warning("Application decision refused. %s", type(exc).__name__)
        refused = True
    except Exception as exc:
        actions.log.warning("Application decision result unknown. %s", type(exc).__name__)
    try:
        source._coordinator_settings(org, person)
        receipt = _receipt(request, org, case, outcome, source)
        if receipt is not None:
            return receipt
        if refused:
            current = review.live(source, org, person, case)
            if current.status != "CLAIMED" or not current.held_by_me or _pin(org, case) != pin:
                return _stale(request, org, name)
            text = ("We could not accept this application. The applicant could not be admitted. " if accepted else
                    "We could not decline this application. We could not confirm your authority. ")
            return actions.message(request, "Application to join", parents, text +
                                   "No decision was recorded. Check the application before trying again. "
                                   "If this continues, ask another Organisation Coordinator for help.",
                                   "Check application", review.case_url(org, case))
    except reads.S015ApplicationNotFound:
        return _stale(request, org, name)
    except reads.S015ApplicationRefused:
        return office.denied(request)
    except (DatabaseError, InterfaceError) as exc:
        actions.log.warning("Decision evidence unavailable. %s", type(exc).__name__)
    return review.uncertain(request, org, verb, name)


@personal_response
@require_http_methods(["GET", "HEAD", "POST"])
def accept(request, org, case):
    return _decide(request, org, case, "ACCEPT")


@personal_response
@require_http_methods(["GET", "HEAD", "POST"])
def decline(request, org, case):
    return _decide(request, org, case, "DECLINE")
