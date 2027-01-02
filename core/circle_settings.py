import logging
from uuid import UUID, uuid4

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import DatabaseError, InterfaceError, transaction
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from core import models
from core.cache import personal_response
from src.intevia.services import circle_applications, circle_requests, committee_refresh, cq, discussion
from src.intevia.services import member_navigation as navigation
from src.intevia.services.circle_participation import CircleAccessRefused
from src.intevia.services.clock import database_now

log = logging.getLogger(__name__)
WORDS = ("No", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine")
ANSWERS = {
    "stale": "This form was used earlier. Nothing was changed. Check the current setting.",
    "lost": "You cannot change this now. Nothing was changed.",
    "closed": "This Circle is not active. Nothing was changed.",
    "busy": "INTEVIA was busy, and nothing was changed. Try again.",
    "unknown": "INTEVIA could not confirm the change. Read this page before you press again.",
}


def number(count, one, more):
    return f"{WORDS[count] if count < 10 else count} {one if count == 1 else more}"


def either(names, separator=" or "):
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + separator + names[-1]


def _role(row, person, at):
    # Whether this person has business here, and what: the Circle's own office, the press itself, and a vote of the Board.
    own = bool(circle_requests.office(row.pk, person, at))
    ordinary = circle_requests.ordinary(row.pk)
    decider = circle_requests.standing(row.parent_organism_id, at)["decider"] if ordinary else None
    turns = bool(ordinary and circle_requests.may_turn(row.pk, person, at))
    votes = decider in ("BOARD", "BOTH") and circle_requests.on_the_board(row.parent_organism_id, person, at)
    return own or turns or votes, own, turns, votes


def offered(person, org, circle, at):
    if at is None:
        return False
    try:
        with transaction.atomic():
            row = models.Circle.objects.filter(parent_organism__organism_id=org, circle_uuid=circle).first()
            return bool(row and _role(row, person.pk, at)[0])
    except (DatabaseError, InterfaceError) as exc:
        log.error("The way to Circle settings could not be read. %s", type(exc).__name__)
        return False


def whom(circle, people, org, at):
    # Whom a member asks while requests are off: the people who can turn them on, by the names the page shows.
    owner = models.LivingOrganism.objects.values_list("pk", flat=True).get(organism_id=org)
    names = people.get("coordinators") or []
    decider = circle_requests.standing(owner, at)["decider"]
    if decider in ("COORDINATOR", "BOTH"):
        above = circle_requests.organisation_coordinators(owner, at)
        lines = [f"If you would like to join, ask {either(above)}, the Organisation Coordinator{'s' if len(above) > 1 else ''}, "
                 "who can turn requests on again." if above else "If you would like to join, ask the Organisation Coordinator."]
        return lines + (["The Board can turn them on too."] if decider == "BOTH" else [])
    if decider == "BOARD":
        lines = ["The Board decides when requests are on again."]
        return ([f"If you would like to join, ask {either(names)}, its Circle Coordinator{'s' if len(names) > 1 else ''}."] if names else []) + lines
    if names:
        return [f"If you would like to join, ask {either(names)}, its Circle Coordinator{'s' if len(names) > 1 else ''}, who can turn requests on again."]
    if people.get("unavailable"):
        return ["If you would like to join, ask a Circle Coordinator."]
    above = circle_requests.organisation_coordinators(owner, at)
    lines = ["This Circle has no Circle Coordinator, who could turn requests on again."]
    return lines + ([f"Ask {either(above)}, who can fill that office."] if above else [])


def _courses(request, org, circle, name, organisation):
    # The same facts as the page "Course visibility" itself. Without them the line stands without its second half.
    from core.education_pages import address
    from src.intevia.services.organism_entitlement_service import entitlement_effective

    try:
        with transaction.atomic():
            on = cq.circle_course_visibility(credential=request.user, organism_uuid=org, circle_uuid=circle)["choice"] == "ON"
            on = on and entitlement_effective(org, "COURSE_MEMBER_VISIBILITY", at=database_now())
    except discussion.DiscussionUnavailable:
        return None
    return {"url": address(org, "visibility", circle=circle),
            "line": f"All members of {organisation}" if on else f"Members of {name} only"}


@transaction.atomic
def _read(request, org, circle):
    actor, owner, at, state = navigation._admitted_scope(request.user, org)
    row = models.Circle.objects.filter(parent_organism_id=owner, circle_uuid=circle).first()
    here, own, turns, votes = _role(row, actor.pk, at) if state == "ACTIVE" and row is not None else (False,) * 4
    if not here:
        raise navigation.NavigationUnavailable()
    page = navigation.member_navigation(credential=request.user, organism_uuid=org, circle_uuid=circle,
                                        include_offices=False, include_people=True)
    shown, organisation = page["selected_circle"], page["organisation"]
    context = {"organisation": organisation, "circle": shown, "anchor": uuid4(), "own": own}
    scope = circle_applications._scope(actor, owner, at, circle)
    if scope is not None:
        waiting = len(circle_applications._coordinator_records([scope], at)[scope.circle][0]) if scope.office else 0
        standing = circle_requests.standing(owner, at)
        thread = circle_requests.open_vote(owner, circle) if standing["decider"] in ("BOARD", "BOTH") else None
        place = circle_requests.board(owner, at) if standing["board"] else None
        context["decides"] = _who(standing, circle_requests.organisation_coordinators(owner, at), own)
        context["policy_url"] = reverse("circle_requests_policy", args=[org])
        context["turns"], context["votes"] = turns, votes and not thread
        context["newest"] = circle_requests.newest(row.pk) or ""
        # The Topic opens for those who may read it, and for nobody else.
        context["vote_url"] = reverse("discussion_topic", args=[org, place, thread]) if thread and votes else None
        context["requests"] = {"on": circle_requests.are_on(row.pk, at), "active": scope.active, "waiting": waiting,
                               "words": number(waiting, "request", "requests")}
    names = (page.get("people") or {}).get("coordinators") or []
    context["holders"] = (either(names, " and ") + (" holds" if len(names) == 1 else " hold") + " the office now") if names else ""
    context["steps"] = [_step(entry, scope is not None) for entry in circle_requests.path(row.pk, at)]
    return context


def _who(standing, coordinators, own):
    # The lines that say who decides here, and the road to them for somebody who does not.
    decider = standing["decider"]
    if decider == "CIRCLE":
        return ["A Circle Coordinator decides whether people can ask to join, on this page."]
    lines = {"COORDINATOR": ["The Organisation Coordinator decides whether people can ask to join, for every Circle."],
             "BOARD": ["The Board decides by vote whether people can ask to join, for every Circle."],
             "BOTH": ["The Board or the Organisation Coordinator decides whether people can ask to join, for every Circle."]}[decider]
    if standing["policy"] != decider:
        lines.append("Your Policy names the Board. No Board can vote now, so the Organisation Coordinator decides.")
    if decider != "BOARD" and coordinators:
        lines.append(f"{either(coordinators, ' and ')} hold{'s' if len(coordinators) == 1 else ''} that office now.")
    return lines + (["A Circle Coordinator still answers each request."] if own else [])


def _step(entry, asked):
    if entry["action"] != circle_requests.ACTION:
        return {"title": "Circle created by " + (entry["name"] or "a former member"), "at": entry["at"],
                "line": "Members can ask to join." if asked else ""}
    line = "Members can ask to join." if entry["is_on"] else (
        number(entry["waiting"], "request was", "requests were") + " waiting." if entry["waiting"] else "No requests were waiting.")
    return {"title": f"Requests to join turned {'on' if entry['is_on'] else 'off'} by " + ("the Board’s vote" if entry["voted"] else entry["name"] or "a former member"),
            "at": entry["at"], "line": line}


def _vote(request, org, circle, on, anchor, seen):
    way = "on" if on else "off"
    try:
        name = navigation.member_navigation(credential=request.user, organism_uuid=org, circle_uuid=circle,
                                            include_offices=False)["selected_circle"]["full_name"]
        return redirect(circle_requests.put_to_board(
            credential=request.user, org=org, key=anchor, circle=circle, choice=way.upper(), predecessor=UUID(seen) if seen else None,
            title=f"Turn {way} requests to join {name}"))
    except (discussion.DiscussionUnavailable, discussion.DiscussionRefused, cq.CQRefused, ValueError) as error:
        log.warning("A vote on requests to join was not put forward. %s", type(error).__name__)
        messages.warning(request, "The vote was not put forward. Nothing was changed. Read this page again.")
        return redirect("circle_settings", org, circle)


def _turn(request, org, circle):
    data = request.POST
    if set(data) - {"csrfmiddlewaretoken", "requests", "anchor", "vote"} or data.get("requests") not in ("on", "off") or request.FILES:
        raise navigation.NavigationUnavailable()
    try:
        anchor = UUID(data.get("anchor", ""))
    except ValueError:
        raise navigation.NavigationUnavailable() from None
    on = data["requests"] == "on"
    if "vote" in data:
        return _vote(request, org, circle, on, anchor, data["vote"])
    try:
        code = circle_requests.turn(credential=request.user, org=org, circle=circle, on=on, anchor=anchor)
    except CircleAccessRefused as error:
        code = "busy" if str(error) == committee_refresh.BUSY else "lost"
    except (DatabaseError, InterfaceError) as exc:
        log.error("Requests to join were not turned. %s", type(exc).__name__)
        code = "unknown"
    if code == "done":
        messages.success(request, f"Requests to join are {data['requests']}.")
    elif code == "already":
        messages.info(request, f"Requests to join were already {data['requests']}. Nothing was changed.")
    else:
        messages.warning(request, ANSWERS[code])
    # Somebody who has lost the office cannot read the settings, and reads the answer on the Circle's own page.
    response = redirect("circle_page" if code == "lost" else "circle_settings", org, circle)
    response.status_code = 303
    return response


@transaction.non_atomic_requests
@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD", "POST"])
def page(request, org, circle):
    from core import circle_recovery

    try:
        if request.method == "POST":
            return _turn(request, org, circle)
        context = _read(request, org, circle)
        context["courses"] = context["own"] and _courses(request, org, circle, context["circle"]["full_name"], context["organisation"]["full_name"])
        card = circle_recovery.card(request, org, circle)
        context["coordinators"] = card and card["label"] and {"url": card["url"], "label": card["label"]}
    except navigation.NavigationUnavailable:
        return render(request, "core/organisation_unavailable.html", {"refused_submission": request.method == "POST"}, status=404)
    except (DatabaseError, InterfaceError) as exc:
        log.error("Circle settings could not be read. %s", type(exc).__name__)
        return render(request, "core/organisation_unavailable.html", status=503)
    context["circle_url"] = reverse("circle_page", args=[org, circle])
    return render(request, "core/circle_settings.html", context)
