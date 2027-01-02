"""Present the current Organisation Coordinator's application work and live office notices."""

from src.intevia.services.person_names import FORMER_MEMBER
from uuid import UUID

from core import application_actions as actions
from core import application_entry as entry
from core.cache import personal_response
from core.models import LOFoundingContentVersion
from django.db import DatabaseError, InterfaceError, transaction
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


_WAITING_FAILURE = "Applications to join could not all be shown just now."


def _waiting_slice(source, person, org):
    source._coordinator_settings(org, person)
    name = org_name(org)
    buffered = {}
    after = None
    while True:
        page = source.read_application_queue(org, person, after=after, limit=20)
        for item in page.items:
            key = item.application_uuid
            buffered.pop(key, None)
            due = None
            if item.status == "WAITING":
                status = "Waiting to be claimed"
            elif item.status == "CLAIMED" and item.held_by_me:
                status = "Claimed by you"
                due = item.due_at
            else:
                continue
            when = "Applied " + actions.stamp(item.submitted_at)
            if due is not None:
                when = ("Overdue since " if item.overdue else "Due ") + actions.stamp(due)
            order = (due is None, due, item.submitted_at, name.casefold(), org, key)
            buffered[key] = (order, {
                "title": display(item.applicant), "organisation": name,
                "waiting": f"{status} · {when}",
                "url": reverse("office_application", args=[org, key]),
            })
        after = page.next_after
        if after is None:
            break
    source._coordinator_settings(org, person)
    return buffered.values()


def waiting_for_you(request):
    """Return waiting applications and the reader's own claims.

    Return (rows, failure). Failure is None or one message.
    Entry status 200 starts office discovery. Status 403 returns
    ([], None). Any status other than 200 or 403 returns
    ([], failure message). During entry or discovery, handle
    S015ApplicationRefused as a 403 and any other exception
    as a failure.

    Read each candidate office in a separate atomic block.
    Check access before paging and again before releasing rows.
    A refusal withholds that office's rows without adding a
    message. Any other exception in that block withholds its
    rows and sets the message. Keep other successful results.

    Keep waiting cases and cases claimed by this reader.
    Held cases never qualify. Each office and case pair has
    at most one row. Put dated claims first, earliest due
    first. For equal deadlines and for undated work, put the
    oldest submission first. Break ties by organisation name
    ignoring case, then by organisation UUID and case UUID.

    Each row gives the applicant label, organisation, status
    line and case link. Claim nothing and consume no notice.
    """
    try:
        with transaction.atomic():
            status = entry.access_status(request)
            if status != 200:
                return [], None if status == 403 else _WAITING_FAILURE
            person = request.intevia_identity
            source = reader()
            offices = source.read_candidate_offices(person, with_open_work=True)
    except reads.S015ApplicationRefused:
        actions.log.warning("Waiting applications refused. Account access lost.")
        return [], None
    except Exception as exc:
        actions.log.warning("Application office discovery failed. %s", type(exc).__name__)
        return [], _WAITING_FAILURE

    rows = []
    failure = None
    for org in offices:
        try:
            with transaction.atomic():
                verified = _waiting_slice(source, person, org)
        except reads.S015ApplicationRefused:
            actions.log.warning("Waiting applications refused. Processing access lost.")
        except Exception as exc:
            actions.log.warning("Waiting application read failed. %s", type(exc).__name__)
            failure = _WAITING_FAILURE
        else:
            rows.extend(verified)
    rows.sort(key=lambda pair: pair[0])
    return [row for _, row in rows], failure


def _work(source, person, org, page):
    waiting = {}
    mine = 0
    while True:
        for item in page.items:
            if item.status == "WAITING":
                waiting[item.application_uuid] = item.applicant
            elif item.status == "CLAIMED" and item.held_by_me:
                mine += 1
        if not page.next_after:
            return waiting, mine
        page = source.read_application_queue(org, person, after=page.next_after, limit=20)


def _notices(request, org, name, waiting, *, on_queue):
    if not actions.notice_visit(request):
        return None
    withdrawal = application_notices.reserve_notice(request.user, request.intevia_identity, office=org)
    if withdrawal:
        return {"kind": "warning", "message": f"An application to join {name} was withdrawn."}
    if not waiting:
        return None
    keys = {n.application_uuid for n in application_notices.read_notices(request.user)
            if n.organism_id == org and n.kind == "NEW_APPLICATION" and n.application_uuid in waiting}
    if not keys:
        return None
    if len(keys) == 1:
        key = next(iter(keys))
        return {"kind": "success", "message": f"There’s a new application to join {name}: {display(waiting[key])}.",
                "url": reverse("office_application", args=[org, key]), "label": "Open application"}
    card = {"kind": "success", "message": f"There are {len(keys)} new applications to join {name}."}
    if not on_queue:
        card.update(url=queue_url(org), label="View applications")
    return card


def home(request, org, name):
    source = reader()
    person = request.intevia_identity
    try:
        with transaction.atomic():
            status = source.read_application_availability(org, person)
            page = source.read_application_queue(org, person, limit=20)
            waiting, mine = _work(source, person, org, page)
            notice = _notices(request, org, name, waiting, on_queue=False)
            source._coordinator_settings(org, person)
    except reads.S015ApplicationRefused:
        actions.log.warning("Application work withheld. Current office not established.")
        return None
    except (DatabaseError, InterfaceError) as exc:
        actions.log.warning("Office work unavailable. %s", type(exc).__name__)
        # The page says that it could not show the work. It does not leave the section out unsaid (C1-1590).
        return {"unread": True}
    return {"summary": (f"{len(waiting)} waiting · {mine} claimed by you" if status == "READY"
                        else "Not accepting applications"), "closed": status == "CLOSED",
            "queue": queue_url(org), "notice": notice}


def display(person):
    """Give back the name to show for a person as the reader of applications gives them: their name where it is
    resolved and not blank, "Former member" where it was severed, and "Name unavailable" for anything else, None
    among it."""
    if person and person.resolution == "RESOLVED" and person.display_name:
        return person.display_name
    if person and person.resolution == "SEVERED":
        return FORMER_MEMBER  # A removed person: main's reader of applications already tells them apart.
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
        with transaction.atomic():
            source._coordinator_settings(org, person)
            if len(values) > 1:
                raise ValueError
            page = source.read_application_queue(org, person, after=UUID(values[0]) if values else None)
            name = org_name(org)
            notice = None
            if not values:
                waiting, _ = _work(source, person, org, page)
                notice = _notices(request, org, name, waiting, on_queue=True)
            source._coordinator_settings(org, person)
            return render(request, "core/application_queue.html", {
                "heading": "Applications to join", "ancestors": parents(org, name)[:1], "org": org,
                "notice": notice, "more": page.next_after,
                "cases": [(row.application_uuid, display(row.applicant), summary(row)) for row in page.items],
            })
    except (ValueError, reads.S015ApplicationNotFound):
        actions.log.warning("Application queue restarted. Invalid or missing boundary.")
        return redirect(queue_url(org))
    except reads.S015ApplicationRefused:
        return denied(request)
    except (DatabaseError, InterfaceError) as exc:
        return failure(request, org, exc)
