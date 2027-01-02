import logging
from uuid import UUID, uuid4

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import DatabaseError, InterfaceError, transaction
from django.shortcuts import redirect, render
from django.views.decorators.http import require_http_methods

from core.cache import personal_response
from core.circle_settings import either
from src.intevia.services import circle_requests, cq, discussion
from src.intevia.services import member_navigation as navigation

log = logging.getLogger(__name__)
TITLE = "Who opens and closes requests to join a Circle"
CHOICES = (
    ("CIRCLE", "Each Circle decides for itself", "Its Circle Coordinator opens and closes requests to join it."),
    ("BOARD", "The Board", "The Board votes on each change, for every Circle."),
    ("COORDINATOR", "The Organisation Coordinator", "The Organisation Coordinator opens and closes requests, for every Circle."),
    ("BOTH", "The Board and the Organisation Coordinator", "Either of them opens and closes requests, for every Circle."),
)
LABELS = {code: label for code, label, _ in CHOICES}


@transaction.atomic
def _read(request, org):
    actor, owner, at, state = navigation._admitted_scope(request.user, org)
    if state == "PROBATIONARY":
        raise navigation.NavigationUnavailable()
    now = circle_requests.standing(owner, at)
    names = circle_requests.organisation_coordinators(owner, at)
    holds = state == "ACTIVE" and circle_requests.is_organisation_coordinator(owner, actor.pk, at)
    sits = now["board"] and state == "ACTIVE" and circle_requests.on_the_board(owner, actor.pk, at)
    thread = circle_requests.open_vote(owner, None) if sits else None
    return {
        "organisation": navigation._organisation_name(org, owner, at), "now": now, "label": LABELS[now["policy"]],
        "choices": [(code, label, words, code == now["policy"]) for code, label, words in CHOICES if now["board"] or code in ("CIRCLE", "COORDINATOR")],
        "direct": holds and not now["board"], "votes": sits and not thread, "thread": thread,
        "board": circle_requests.board(owner, at) if now["board"] else None,
        "names": either(names, " and ") if names else "", "many": len(names) > 1,
        "steps": [{"title": LABELS[row["choice"]], "at": row["at"],
                   "line": "By the Board’s vote." if row["voted"] else "By " + (row["name"] or "a former member") + "."}
                  for row in circle_requests.policy_path(owner, at)],
        "anchor": uuid4(), "title": TITLE}


def _change(request, org, context):
    data = request.POST
    if set(data) - {"csrfmiddlewaretoken", "choice", "seen", "anchor"} or data.get("choice", "") not in ("", *LABELS):
        raise navigation.NavigationUnavailable()
    try:
        anchor, seen = UUID(data.get("anchor", "")), UUID(data["seen"]) if data.get("seen") else None
    except ValueError:
        raise navigation.NavigationUnavailable() from None
    choice = data.get("choice")
    if not choice or choice == context["now"]["policy"]:
        messages.info(request, "This is already how it is. Nothing was changed.")
    elif context["direct"]:
        cq.decide_circle_requests(credential=request.user, organism_uuid=org, request_uuid=anchor, predecessor=seen, choice=choice)
        messages.success(request, f"Saved. {LABELS[choice]}.")
    elif context["votes"]:
        return redirect(circle_requests.put_to_board(credential=request.user, org=org, key=anchor, title=TITLE, choice=choice, predecessor=seen))
    else:
        messages.warning(request, "You cannot change this now. Nothing was changed.")
    return redirect("circle_requests_policy", org)


@transaction.non_atomic_requests
@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD", "POST"])
def page(request, org):
    try:
        context = _read(request, org)
        if request.method == "POST":
            try:
                return _change(request, org, context)
            except (cq.CQRefused, discussion.DiscussionRefused, discussion.DiscussionUnavailable) as error:
                log.warning("Who opens requests to join was not changed. %s", type(error).__name__)
                messages.warning(request, "This was not changed. The setting may have changed while the page was open. Read it again.")
                return redirect("circle_requests_policy", org)
    except navigation.NavigationUnavailable:
        return render(request, "core/organisation_unavailable.html", {"refused_submission": request.method == "POST"}, status=404)
    except (DatabaseError, InterfaceError) as exc:
        log.error("Who opens requests to join could not be read. %s", type(exc).__name__)
        return render(request, "core/organisation_unavailable.html", status=503)
    return render(request, "core/circle_requests_policy.html", context)
