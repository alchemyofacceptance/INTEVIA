"""Present the current Organisation Coordinator's application work and live office notices."""

from uuid import UUID

from core import application_actions as actions
from core import application_entry as entry
from core.cache import personal_response
from core.models import Application, LOFoundingContentVersion
from django.db import DatabaseError, InterfaceError
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_safe
from src.intevia.services import application_notices
from src.intevia.services import organism_application_reads as reads


def reader():
    return reads.OrganismApplicationReader(authority=None, clock=None)


def queue_url(org):
    return reverse("application_queue", args=[org])


def org_name(org):
    return LOFoundingContentVersion.objects.filter(living_organism__organism_id=org, version=1).values_list(
        "name", flat=True).first() or "Organisation name unavailable"


def parents(org, name):
    return [(name, reverse("organisation_home", args=[org])), ("Applications to join", queue_url(org))]


def _notices(request, org, name):
    events = [n for n in application_notices.read_notices(request.user)
              if n.organism_id == org and n.kind in {"NEW_APPLICATION", "WITHDRAWAL"}]
    others = set(Application.objects.filter(living_organism__organism_id=org,
                 application_uuid__in=[n.application_uuid for n in events]).exclude(
                     applicant=request.intevia_identity).values_list("application_uuid", flat=True))
    texts = {}
    for event in events:
        if event.application_uuid in others:
            texts[event.event_uuid] = (f"There’s a new application to join {name}." if event.kind == "NEW_APPLICATION"
                                       else f"An application to join {name} was withdrawn.")
    return list(texts.values())


def home(request, org, name):
    source = reader()
    person = request.intevia_identity
    try:
        status = source.read_application_availability(org, person)
        waiting = mine = 0
        cursor = None
        while True:
            page = source.read_application_queue(org, person, after=cursor, limit=20)
            waiting += sum(row.status == "WAITING" for row in page.items)
            mine += sum(row.status == "CLAIMED" and row.held_by_me for row in page.items)
            cursor = page.next_after
            if not cursor:
                break
        notices = _notices(request, org, name)
        source._coordinator_settings(org, person)
    except reads.S015ApplicationRefused:
        actions.log.warning("Application work withheld. Current office not established.")
        return None
    except (DatabaseError, InterfaceError) as exc:
        actions.log.warning("Office work unavailable. %s", type(exc).__name__)
        return None
    return {"summary": (f"{waiting} waiting · {mine} claimed by you" if status == "READY"
                        else "Not accepting applications"), "closed": status == "CLOSED",
            "queue": queue_url(org), "notices": notices}


def display(person):
    if person and person.resolution == "RESOLVED" and person.display_name:
        return person.display_name
    return "Name unavailable"


def summary(item):
    parts = ["Applied " + actions.stamp(item.submitted_at)]
    if item.status == "WAITING":
        parts.append("Waiting to be claimed")
    if item.status == "HELD":
        parts.append("On hold")
    if item.holder:
        parts.append("Claimed by you" if item.held_by_me else "Claimed by " + display(item.holder))
    if item.due_at:
        parts.append(("Overdue since " if item.overdue else "Due ") + actions.stamp(item.due_at))
    return " · ".join(parts)


def failure(request, org, exc):
    actions.log.warning("Application queue read failed. %s", type(exc).__name__)
    return actions.message(request, "Applications to join", parents(org, "Organisation")[:1],
                           "We could not show the application queue. We could not check the records. "
                           "Opening this page changed nothing. Try again. If this continues, ask another "
                           "Organisation Coordinator for help.", "Try again", queue_url(org), status=503)


def denied(request):
    actions.log.warning("Application queue refused. Current processing authority not confirmed.")
    return entry.access_card(request)


@personal_response
@require_safe
def queue(request, org):
    status = entry.access_status(request)
    if status != 200:
        return entry.access_card(request, status)
    source = reader()
    person = request.intevia_identity
    values = request.GET.getlist("after")
    try:
        source._coordinator_settings(org, person)
        if len(values) > 1:
            raise ValueError
        page = source.read_application_queue(org, person, after=UUID(values[0]) if values else None)
        name = org_name(org)
        notices = _notices(request, org, name) if not values else ()
        source._coordinator_settings(org, person)
    except (ValueError, reads.S015ApplicationNotFound):
        actions.log.warning("Application queue restarted. Invalid or missing boundary.")
        return redirect(queue_url(org))
    except reads.S015ApplicationRefused:
        return denied(request)
    except (DatabaseError, InterfaceError) as exc:
        return failure(request, org, exc)
    return render(request, "core/application_queue.html", {
        "heading": "Applications to join", "ancestors": parents(org, name)[:1], "org": org,
        "work": {"notices": notices, "queue": queue_url(org)}, "more": page.next_after,
        "cases": [(row.application_uuid, display(row.applicant), summary(row)) for row in page.items],
    })
