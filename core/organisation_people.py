"""The pages of an organisation's people: the list, a member's path, and a person's own membership (direction 249)."""
import logging

from django.contrib.auth.decorators import login_required
from django.db import DatabaseError, InterfaceError, transaction
from django.shortcuts import redirect, render
from django.views.decorators.http import require_http_methods

from core import organisation_chips
from core.application_actions import stamp
from core.cache import personal_response
from core.paging import page_list
from src.intevia.services import member_navigation as navigation
from src.intevia.services import organisation_people as reads
from src.intevia.services.organism_membership_service import OrganismMembershipReader

log = logging.getLogger(__name__)


def _refused(request):
    return render(request, "core/organisation_unavailable.html", status=404)


def _failed(request, exc):
    log.error("People could not be read. %s", type(exc).__name__)
    return render(request, "core/organisation_people_failed.html", status=503)


def _paged(rows, request, name, label):
    paging = page_list(rows, request.GET, page_key=f"{name}_page", size_key=f"{name}_show", anchor=name, label=label)
    # A list by name has a page before and a page after, and no newer one.
    return {**paging, "back": "Previous", "on": "Next"} if name == "members" else paging


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD"])
def people(request, org):
    try:
        found = reads.people(credential=request.user, organism_uuid=org)
    except (navigation.NavigationUnavailable, reads.PeopleUnavailable):
        return _refused(request)
    except (DatabaseError, InterfaceError) as exc:
        return _failed(request, exc)
    wanted = " ".join(request.GET.get("name", "").split())[:200]
    lists = {key: [row for row in found[key] if wanted.casefold() in row["name"].casefold()] for key in ("coordinators", "present", "past")}
    return render(request, "core/organisation_people.html", {
        "organisation": found["organisation"], "library_org": org, "coordinator": found["coordinator"], "wanted": wanted,
        "coordinators": lists["coordinators"],
        "coordinators_total": len(found["coordinators"]), "count": found["count"], "opens": found["opens"],
        "present_total": len(found["present"]), "past_total": len(found["past"]),
        "present": _paged(lists["present"], request, "members", "members"),
        "past": _paged(lists["past"], request, "left", "people who left")})


def _path_context(request, found):
    paging = _paged(found["path"], request, "path", "entries")
    return {**found, "total": len(found["path"]), "paging": paging, "rows": paging["rows"],
            "first": paging["start"] + 1, "last": paging["start"] + len(paging["rows"])}


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD"])
def member(request, org, membership):
    try:
        found = reads.member(credential=request.user, organism_uuid=org, membership=membership)
    except (navigation.NavigationUnavailable, reads.PeopleUnavailable):
        log.warning("Member path refused. Not an Organisation Coordinator here, or no such member.")
        return _refused(request)
    except (DatabaseError, InterfaceError) as exc:
        return _failed(request, exc)
    if found.get("own"):
        return redirect("my_membership", org=org)
    return render(request, "core/organisation_member.html", {**_path_context(request, found), "library_org": org})


def own_tab(request, org=None):
    """You, Organisation: the chips of this person's organisations, and the membership of the one that is chosen, or of the
    first. "chips" is None where the read failed. NavigationUnavailable where the chosen one is not theirs."""
    from core import application_entry

    context = {"you_tab": "organisation", "chips": None, "application_entry_status": application_entry.access_status(request)}
    try:
        mine = [row.organism_id for row in OrganismMembershipReader().list_own_memberships(request.intevia_identity)]
        chips, unread = organisation_chips.read(request.intevia_identity, mine, chosen=org, route="my_membership")
        chips.sort(key=lambda chip: chip["short_label"].casefold())
        found = reads.own(credential=request.user, organism_uuid=org) if org else None
        while chips and not found:
            try:
                found = reads.own(credential=request.user, organism_uuid=chips[0]["organism_uuid"])
            except (navigation.NavigationUnavailable, reads.PeopleUnavailable):
                # That membership ended after the chips were read. The page goes on with the next one, or with none.
                chips.pop(0)
        if found:
            # Main's leaving command admits an active member and one on probation. When it admits a suspended one too, this goes.
            context.update(_path_context(request, found), can_leave=found["standing"] not in ("Suspended", "Restricted"))
            if org is None:
                chips[0]["current"] = True
            context["demo_membership"] = any(chip.get("demonstration") and chip["current"] for chip in chips)
        return {**context, "chips": None if unread and not chips else chips, "chips_unread": organisation_chips.UNREAD if unread else ""}
    except (DatabaseError, InterfaceError) as exc:
        log.error("Own organisations could not be read. %s", type(exc).__name__)
        return context


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD"])
def mine(request, org):
    try:
        return render(request, "core/you.html", own_tab(request, org))
    except (navigation.NavigationUnavailable, reads.PeopleUnavailable):
        return _refused(request)


def before(request, org, application):
    """What the Coordinator reads on an application from somebody who was a member before. False where it could not be read:
    the page then says so, because an answer must not be given in the belief that this person is new."""
    try:
        with transaction.atomic():
            found = reads.earlier(credential=request.user, organism_uuid=org, application=application)
        return found and {**found, "when": stamp(found["left_at"])}
    except Exception as exc:
        log.error("Earlier membership could not be read. %s", type(exc).__name__)
        return False
