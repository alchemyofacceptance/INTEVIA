"""Bind Coordinator review and claim to a live case in the selected organisation."""

from core import application_actions as actions
from core import application_entry as entry
from core import application_office as office
from core import organisation_people
from core.cache import personal_response
from django.db import DatabaseError, InterfaceError
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods, require_safe
from src.intevia.services import organism_application_reads as reads


def case_url(org, case):
    return reverse("office_application", args=[org, case])


def live(source, org, person, case):
    after = None
    while True:
        page = source.read_application_queue(org, person, after=after, limit=20)
        for row in page.items:
            if row.application_uuid == case:
                return row
        after = page.next_after
        if not after:
            raise reads.S015ApplicationNotFound("No current office case")


def known(org):
    # Call only after the Coordinator check has passed. A failed lookup must not hide the message.
    try:
        return office.org_name(org)
    except (DatabaseError, InterfaceError):
        return "Organisation"


def ended(request, org, name="Organisation"):
    return actions.message(request, "Application to join", office.parents(org, name),
                           "This application is no longer waiting for a decision.",
                           "Back to applications", office.queue_url(org), kind="warning", status=404)


def unavailable(request, org, name, row):
    if row.status == "HELD":
        text = "This application is on hold. You can’t decide it now."
    else:
        text = "This application has already been claimed."
    return actions.message(request, "Application to join", office.parents(org, name), text,
                           "Back to applications", office.queue_url(org), kind="warning")


def uncertain(request, org, verb, name="Organisation"):
    lines = [f"We could not confirm whether the application was {verb}.",
             "We lost contact before we could check the result.", "It may have been recorded.",
             "Check applications before trying again.", "If you need help, ask another Organisation Coordinator."]
    return actions.message(request, "Applications to join", office.parents(org, name)[:1], " ".join(lines),
                           "Check applications", office.queue_url(org), kind="refusal", status=503,
                           lines=lines, logged=False)


def presses(request, org, case, name, row):
    # Claim and Accept are pressed on this page, so each carries its own intent for its own address.
    if row.status != "CLAIMED":
        return {"claim_intent": actions.intent(request, "claim", org, case,
                                               path_info=reverse("claim_application", args=[org, case]))}
    from core.application_decision import _pin
    pin = _pin(org, case)
    return {"accepted_means": f"If you accept, the applicant becomes a member of {name} at once.",
            "accept_intent": pin and actions.intent(request, "ACCEPT", org, case, pin,
                                                    path_info=reverse("accept_application", args=[org, case]))}


@personal_response
@require_safe
def detail(request, org, case):
    status = entry.access_status(request)
    if status != 200:
        return entry.access_card(request, status)
    person = request.intevia_identity
    source = office.reader()
    name = None
    try:
        owner, _, _ = source._coordinator_settings(org, person)
        name = office.org_name(org)
        live(source, org, person, case)
        application = source.read_application(case, person)
        if application.living_organism_id != owner.pk or application.answer is None:
            return ended(request, org, name)
        row = live(source, org, person, case)
    except reads.S015ApplicationNotFound:
        return ended(request, org, name or "Organisation")
    except reads.S015ApplicationRefused:
        return office.denied(request)
    except (DatabaseError, InterfaceError) as exc:
        return office.failure(request, org, exc)
    if row.status != "WAITING" and not (row.status == "CLAIMED" and row.held_by_me and row.due_at):
        return unavailable(request, org, name, row)
    return render(request, "core/office_application.html", {
        "heading": "Application to join", "ancestors": office.parents(org, name),
        "org": org, "case": case, "applicant": office.display(row.applicant),
        "submitted": actions.stamp(row.submitted_at), "question": application.question_text,
        "answer": application.answer, "earlier": organisation_people.before(request, org, case), "queue": office.queue_url(org),
        "due": actions.stamp(row.due_at) if row.status == "CLAIMED" else "",
        "overdue": row.overdue, **presses(request, org, case, name, row),
    })


@personal_response
@require_http_methods(["GET", "HEAD", "POST"])
def claim(request, org, case):
    status = entry.access_status(request)
    if status != 200:
        return entry.access_card(request, status)
    person = request.intevia_identity
    source = office.reader()
    name = None
    try:
        source._coordinator_settings(org, person)
        name = office.org_name(org)
        row = live(source, org, person, case)
        if row.status != "WAITING":
            if row.status == "CLAIMED" and row.held_by_me:
                return redirect(case_url(org, case))
            return unavailable(request, org, name, row)
    except reads.S015ApplicationNotFound:
        return ended(request, org, name or "Organisation")
    except reads.S015ApplicationRefused:
        return office.denied(request)
    except (DatabaseError, InterfaceError) as exc:
        return office.failure(request, org, exc)
    parents = office.parents(org, name)
    if request.method != "POST":
        return render(request, "core/application_confirm.html", {
            "heading": "Claim this application?", "crumb": "Application to join", "ancestors": parents,
            "intent": actions.intent(request, "claim", org, case),
            "explanation": "You’ll be responsible for the decision.",
            "submit": "Claim application", "cancel": case_url(org, case),
        })
    key = actions.confirmed(request, "claim", org, case)
    if not key:
        return actions.message(request, "Application to join", parents, actions.INVALID,
                               "Open a fresh form", request.path)
    try:
        command = actions.service.ClaimApplicationCommand(**actions.command_fields(request, key),
                                                         application_uuid=case)
        actions.gateway().claim_application(command)
    except actions.REFUSALS as exc:
        actions.log.warning("Claim refused. %s", type(exc).__name__)
        try:
            current = live(source, org, person, case)
        except reads.S015ApplicationNotFound:
            return ended(request, org, name)
        except reads.S015ApplicationRefused:
            return office.denied(request)
        except (DatabaseError, InterfaceError) as error:
            return office.failure(request, org, error)
        if current.status != "WAITING":
            return redirect(case_url(org, case))
        return actions.message(request, "Application to join", parents,
                               "We could not claim this application. We could not confirm your authority. "
                               "This request made no change. Check applications. If this continues, ask another "
                               "Organisation Coordinator.", "Check applications", office.queue_url(org))
    except Exception as exc:
        actions.log.warning("Claim result unknown. %s", type(exc).__name__)
        return uncertain(request, org, "claimed", name)
    return redirect(case_url(org, case))
