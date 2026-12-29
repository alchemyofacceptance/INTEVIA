"""Show only the signed-in applicant's attempts, outcomes and delivered notices."""

from uuid import UUID

from core import application_actions as actions
from core import application_entry as entry
from core.cache import personal_response
from core.models import ApplicationWithdrawal
from django.db import DatabaseError, InterfaceError, transaction
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods, require_safe
from src.intevia.services import application_notices
from src.intevia.services import organism_application_reads as reads

_STATUS = {
    "WAITING": "Waiting for an Organisation Coordinator.",
    "PENDING": "Your application is pending.",
    "CLAIMED": "An Organisation Coordinator is reviewing your application.",
    "HELD": "Your application is on hold.",
    "WITHDRAWN": "You withdrew this application. No one can see your reason.",
    "DECLINE": "Your application was declined.",
    "ACCEPT": "Your application was accepted.",
}
_LIVE = {"WAITING", "PENDING", "CLAIMED", "HELD"}
_FALLBACK = "Organisation name unavailable"


def parents():
    return [("Organisation", reverse("f0-organisation")), ("My applications", reverse("my_applications"))]


def _status(item):
    return _STATUS.get(item.status, "We can’t show progress on this application.")


def withdrawn_at(person, key):
    now = actions.database_now()
    return ApplicationWithdrawal.objects.filter(
        application__applicant=person, application__application_uuid=key, effective_at__lte=now,
        recorded_at__lte=now).values_list("recorded_at", flat=True).first()


def _personal_notices(request):
    if not actions.notice_visit(request):
        return None
    item = application_notices.reserve_notice(request.user, request.intevia_identity)
    if not item or item.resulting_state not in {"ACCEPTED", "DECLINED"}:
        return None
    name = item.organisation_name or _FALLBACK
    when = actions.stamp(item.submitted_at)
    if item.resulting_state == "ACCEPTED":
        return {"kind": "success", "message": f"Welcome to {name}. Your application of {when} was accepted.",
                "label": "Open organisation", "url": reverse("organisation_home", args=[item.organism_id])}
    return {"kind": "warning", "message": f"Your application of {when} to join {name} was declined.",
            "label": "Open application", "url": reverse("my_application", args=[item.application_uuid])}


def failure(request, exc):
    actions.log.warning("My applications read failed. %s", type(exc).__name__)
    return actions.message(request, "My applications", parents()[:1],
                           "We could not show your applications. We could not check the records. Opening this page "
                           "changed nothing. Try again. If this continues, ask an Organisation Coordinator for help.",
                           "Try again", request.path, status=503)


def missing(request):
    actions.log.warning("Personal application refused. No such attempt in this account.")
    return actions.message(request, "My applications", parents()[:1],
                           "We could not find this application in your account.",
                           "My applications", reverse("my_applications"), status=404)


def reader():
    return reads.OrganismApplicationReader(authority=None, clock=None)


_HOME_FAILURE = "Your applications could not be shown just now."


def home_rows(request):
    person = getattr(request, "intevia_identity", None)
    if not isinstance(person, reads.Identity) or person.credential_id != request.user.pk:
        return [], _HOME_FAILURE
    try:
        with transaction.atomic():
            items = reader().read_home_applications(person)
            rows = []
            for item in items:
                when = ("Answered " if item.status in {"ACCEPT", "DECLINE"} else
                        "Since " if item.status_at is not None else "Applied ")
                rows.append({"key": item.application_uuid, "name": item.organisation_name or _FALLBACK,
                             "status": _status(item), "when": when + actions.stamp(
                                 item.status_at or item.submitted_at)})
            return rows, None
    except Exception as exc:
        actions.log.warning("Your applications read failed. %s", type(exc).__name__)
        return [], _HOME_FAILURE


@personal_response
def listing(request):
    """Show the signed-in person's own applications, newest first.

    With no before key, show the first page. An eligible visit
    may reserve and display one acceptance or decline notice.
    With one before UUID, show earlier attempts without a notice.
    Redirect to My applications without a page key if before
    occurs more than once, is not a UUID or does not identify
    an available attempt by this person.

    A database or interface error or a refused application read
    shows the failure page with status 503. Mark each response
    private and no-store and vary it by Cookie.
    """
    values = request.GET.getlist("before")
    try:
        if len(values) > 1:
            raise ValueError
        before = UUID(values[0]) if values else None
        with transaction.atomic():
            page = reader().read_my_applications(request.intevia_identity, before=before)
            notice = _personal_notices(request) if before is None else None
            rows = [{"key": a.application_uuid, "name": a.organisation_name or _FALLBACK,
                     "at": actions.stamp(a.submitted_at), "status": _status(a)} for a in page.attempts]
            return render(request, "core/my_applications.html", {
                "heading": "My applications", "ancestors": parents()[:1], "rows": rows,
                "notice": notice, "older": page.next_before,
            })
    except (ValueError, reads.S015ApplicationNotFound):
        actions.log.warning("Personal list restarted. Invalid or unavailable page.")
        return redirect("my_applications")
    except (DatabaseError, InterfaceError, reads.S015ApplicationRefused) as exc:
        return failure(request, exc)


def attempt(source, person, key):
    source._own_attempt(person, key, source._database_time())
    before = None
    while True:
        page = source.read_my_applications(person, before=before, limit=20)
        for item in page.attempts:
            if item.application_uuid == key:
                return item
        before = page.next_before
        if not before:
            raise reads.S015ApplicationNotFound("application not found")


@personal_response
@require_safe
def detail(request, case):
    status = entry.access_status(request)
    if status != 200:
        return entry.access_card(request, status)
    person = request.intevia_identity
    source = reader()
    try:
        item = attempt(source, person, case)
        withdrawn = withdrawn_at(person, case) if item.status == "WITHDRAWN" else None
        detail = source.read_my_application(case, person)
    except reads.S015ApplicationNotFound:
        return missing(request)
    except (DatabaseError, InterfaceError, reads.S015ApplicationRefused) as exc:
        return failure(request, exc)
    name = item.organisation_name or _FALLBACK
    heading = "Your application to join " + name
    visible = item.status != "WITHDRAWN" and detail.answer is not None
    effect = ""
    if item.status == "CLAIMED" and item.due_at:
        effect = "Decision due " + actions.stamp(item.due_at) + "."
        if item.overdue:
            effect += " The decision is overdue."
    if item.status == "ACCEPT" and not item.can_open_organisation:
        effect = "You can’t open this organisation with this account now."
    return render(request, "core/my_application.html", {
        "heading": heading, "crumb": "Application to join " + name, "ancestors": parents(),
        "status": _status(item), "effect": effect, "state": item.status, "case": case,
        "submitted": actions.stamp(item.submitted_at), "withdrawn": actions.stamp(withdrawn),
        "question": detail.question_text if visible else None, "answer": detail.answer if visible else None,
        "can_withdraw": item.status in _LIVE and visible,
        "home": item.organisation_uuid if item.status == "ACCEPT" and item.can_open_organisation else None,
    })


def _ended(request, item):
    name = item.organisation_name or _FALLBACK
    bound = (request, "Your application to join " + name, parents())
    mine = reverse("my_applications")
    if item.status == "WITHDRAWN":
        at = withdrawn_at(request.intevia_identity, item.application_uuid)
        if not at:
            raise reads.S015ApplicationRefused("Missing withdrawal time")
        return actions.message(*bound, f"You withdrew your application to {name} on {actions.stamp(at)}.",
                               "My applications", mine, kind="warning", status=200)
    if item.status in {"ACCEPT", "DECLINE"}:
        return actions.message(*bound, "We could not withdraw your application. It already has a decision. "
                               "This request made no change. Open My applications to see the decision. "
                               "If you need help, ask an Organisation Coordinator.", "My applications", mine)
    return actions.message(*bound, actions.INVALID, "My applications", mine)


@personal_response
@require_http_methods(["GET", "HEAD", "POST"])
def withdraw(request, case):
    status = entry.access_status(request)
    if status != 200:
        return entry.access_card(request, status)
    person = request.intevia_identity
    source = reader()
    mine = reverse("my_applications")
    try:
        item = attempt(source, person, case)
        if item.status not in _LIVE:
            return _ended(request, item)
        name = item.organisation_name or _FALLBACK
        heading = f"Withdraw your application to {name}?"
        if request.method != "POST":
            return render(request, "core/application_confirm.html", {
                "heading": heading, "crumb": "Application to join " + name, "ancestors": parents(),
                "intent": actions.intent(request, "withdraw", case),
                "explanation": "If you withdraw, your reason stays in the record but no one is shown it. "
                               "This ends this application.",
                "withdrawal": True, "submit": "Withdraw application", "cancel": reverse("my_application", args=[case]),
            })
        key = actions.confirmed(request, "withdraw", case)
        if not key:
            return actions.message(request, heading, parents(), actions.INVALID, "Open a fresh form", request.path)
    except reads.S015ApplicationNotFound:
        return missing(request)
    except (DatabaseError, InterfaceError, reads.S015ApplicationRefused) as exc:
        return failure(request, exc)
    try:
        command = actions.service.WithdrawApplicationCommand(**actions.command_fields(request, key),
                                                             application_uuid=case)
        actions.gateway().withdraw_application(command)
    except Exception as exc:
        actions.log.warning("Withdrawal did not return a receipt. %s", type(exc).__name__)
        try:
            latest = attempt(source, person, case)
            if latest.status in {"WITHDRAWN", "ACCEPT", "DECLINE"}:
                return _ended(request, latest)
        except (DatabaseError, InterfaceError, actions.service.S015ApplicationError) as read_error:
            actions.log.warning("Withdrawal check failed. %s", type(read_error).__name__)
        if isinstance(exc, actions.REFUSALS):
            return actions.message(request, heading, parents(), "We could not withdraw your application. "
                                   "We could not confirm permission to withdraw it. This request made no change. "
                                   "Check My applications. If this continues, ask an Organisation Coordinator.",
                                   "My applications", mine)
        return actions.message(request, heading, parents(), "We could not confirm whether your application was "
                               "withdrawn. We lost contact before we could check the result. It may have been "
                               "recorded. Check My applications before trying again. If you need help, ask an "
                               "Organisation Coordinator.", "My applications", mine, kind="warning", status=503)
    return redirect("withdraw_application", case=case)
