"""Nominate for a Board office, from the Board's page.

Any trustee presses one button and chooses a trustee, themselves included. The first press
calls the election and the later ones add to it, by main's own acts (core/election_pages.py):
nobody has to know the difference. Main still decides who may call and who may nominate.
"""
import logging
from uuid import UUID, uuid4, uuid5

from django.contrib.auth.decorators import login_required
from django.db import DatabaseError, IntegrityError, transaction
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from core import discussion_forms as forms
from core import election_pages as pages
from core.cache import personal_response
from src.intevia.services import cq, discussion, discussion_posts, election_pages, elections, member_navigation
from src.intevia.services.care_assistance import SettingRefused
from src.intevia.services.person_names import shown_name_sql

log = logging.getLogger(__name__)

CANNOT_CALL = ("This election has not been called yet, and INTEVIA could not call it for you. "
               "Ask your Board's Coordinator to press Nominate first. After that any trustee can add a name.")
NOT_READY = "An election cannot be called for this office yet."


def trustees(circle_uuid):
    """The Board's sitting trustees, for the list a nomination is chosen from."""
    return discussion._rows(f"""
        SELECT p.identity_id AS person, m.membership_uuid, {shown_name_sql("p.id")} AS name
          FROM public.core_circleparticipation t JOIN public.core_circle c ON c.id=t.circle_id
          JOIN public.core_organismmembership m ON m.id=t.membership_id
          JOIN public.core_identity p ON p.id=m.identity_id
         WHERE c.circle_uuid=%s AND t.effective_at<=public.intevia_clock_statement()
           AND public.disc_member_state(m.living_organism_id,p.id,public.intevia_clock_statement())='ACTIVE'
           AND NOT EXISTS (SELECT FROM public.core_circleparticipationend e WHERE e.participation_id=t.id
                           AND e.effective_at<=public.intevia_clock_statement())
         ORDER BY 3,1""", [circle_uuid])


def standing(row):
    if row["withdrawn"]:
        return "Withdrawn"
    if row["stood"]:
        return "Put their own name forward"
    return "Accepted" if row["accepted"] else "Asked, and has not answered yet"


def _read(request, org, office):
    """The office, the Board, and the election for it if one is open."""
    from src.intevia.services.office_record import office_record

    record = office_record(credential=request.user, organism_uuid=org, office_definition_uuid=office)
    facts = record["office"]
    directory = member_navigation.member_navigation(credential=request.user, organism_uuid=org)
    board = next((c for c in directory["circles"] if c["kind"] == "GOVERNANCE"), None)
    if not facts.get("code") or board is None:
        raise discussion.DiscussionUnavailable()
    circle = board["circle_uuid"]
    called = election_pages.open_call(credential=request.user, organism_uuid=org, code=facts["code"])
    election = called and election_pages.nominations(credential=request.user, organism_uuid=org,
                                                     thread_uuid=called["thread_uuid"], circle_uuid=circle)
    return directory, facts, circle, called, election


def _press(request, org, office, key, facts, circle, called):
    """Call the election if nobody has, then add this nomination to it.

    Three steps, each ended before the next, because main's office record and main's office command each take
    their own top-level transaction and cannot join another (direction 173). The call: the Topic and its election
    together, or neither. Then the office's proposal, alone. Then the nomination that cites it. A press that
    stops after the call finds the election open at the next press, and one that stops after the proposal finds
    the proposal: neither is made twice.
    """
    if called:
        thread = called["thread_uuid"]
    else:
        context, citation, category = pages._context(request, org, office)
        if "refused" in context:
            raise discussion.DiscussionRefused(code="form")
        thread = uuid5(key, "thread")
        scope = dict(credential=request.user, organism_uuid=org, circle_uuid=circle, thread_uuid=thread)
        with transaction.atomic():
            topic = discussion_posts.start_topic(
                **scope, category_uuid=category, post_uuid=uuid5(key, "post"), request_uuid=uuid5(key, "topic"),
                title=context["title"], markdown=f"Nominations for {facts['label']} are open. "
                "An Organisation Coordinator can nominate a trustee from the Board's page.", topic_type="SUGGESTION")
            elections.call(**scope, **citation, request_uuid=uuid5(key, "election-call"), version_uuid=topic["version"])
    scope = dict(credential=request.user, organism_uuid=org, circle_uuid=circle, thread_uuid=thread)
    election = election_pages.nominations(credential=request.user, organism_uuid=org, thread_uuid=thread,
                                          circle_uuid=circle)
    return pages._nominate(request, scope, key, election)


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD", "POST"])
def nominate(request, org, office):
    posting = request.method == "POST"
    try:
        directory, facts, circle, called, election = _read(request, org, office)
    except (discussion.DiscussionUnavailable, member_navigation.NavigationUnavailable, SettingRefused):
        return forms._unavailable(request, org, refused_submission=posting)
    board_url = reverse("circle_page", args=(org, circle))
    people = election["people"] if election else trustees(circle)
    open_ = bool(election) and pages.nominating(election)
    reader = getattr(request.intevia_identity, "identity_id", None)
    rows = [row | {"standing": standing(row)} | pages.second_facts(request, org, circle, called["thread_uuid"], election, row)
            for row in (election["rows"] if election else [])]
    for row in rows:
        if open_ and row["person"] == reader and pages._state(row) == "waiting":
            row.update(pages.answer_forms(request, org, circle, called["thread_uuid"], row))
    # Somebody already nominated is not offered again: they answer the nomination they have.
    there = {row["person"] for row in rows if not row["withdrawn"]}
    people = [person for person in people if person["person"] not in there]
    # Main's two answers for this reader, read when the page is drawn: a reader who may not call the election, or
    # may not put somebody forward for an office, is told who can and is shown no button (direction 183).
    try:
        proposal = None if called else pages.call_proposal(request.user, org, facts["code"])
        may = pages.who_may(request.user, org, circle, proposal)
    except (discussion.DiscussionUnavailable, DatabaseError):
        return forms._unavailable(request, org, refused_submission=posting)
    cannot = pages.cannot(may, called=bool(called), office_election=True)
    route = election["plan"].get("nomination") if election else None
    others = route == "A" or (election["holds_office"] if election else may["calls"])
    if not cannot and not others:
        # The election's rule lets this reader put forward their own name alone, or nobody (the Topic's own
        # panel reads the rule the same way, core/election_pages.py nominations_panel).
        people = [row for row in people if row["person"] == reader] if route in ("A", "C") else []
        if not people and not (route in ("A", "C") and reader in there):
            cannot = [pages.ONLY_BOARD_NOMINATES + (
                f" Ask {pages._names(may['board_coordinators'])}." if may["board_coordinators"] else "")]
    context = {
        "organisation": directory["organisation"], "home": reverse("organisation_home", args=(org,)),
        "cannot": cannot, "own_name_only": not others and not cannot,
        "board_url": board_url, "office": facts, "people": people, "rows": rows,
        "closes": election["deadline"] if open_ else None, "closed": bool(election) and not open_,
        "second": bool(election) and bool(election["plan"].get("second")),
        "not_seconded": pages.NOT_SECONDED if any(row.get("second") == "missing" for row in rows) else "",
        "topic_url": reverse("discussion_topic", args=(org, circle, called["thread_uuid"])) + "#vote" if called else None,
        "action": reverse("election_nominate", args=(org, office)), "key": request.POST.get("key") or uuid4(),
        "chosen": request.POST.get("person", ""), "statement": request.POST.get("statement", ""),
    }
    if not posting:
        return render(request, "core/election_nominate.html", context)
    if cannot:
        context["problem"] = cannot[0]
        return render(request, "core/election_nominate.html", context, status=409)
    try:
        key = UUID(request.POST.get("key", ""))
        try:
            context["done"] = _press(request, org, office, key, facts, circle, called)
        except IntegrityError as error:
            cq.translate_refusal(error)
    except discussion.DiscussionUnavailable:
        context["problem"] = NOT_READY if not called else discussion.UNAVAILABLE
    except discussion.DiscussionRefused as refused:
        words = str(refused) if isinstance(refused, (cq.CQRefused, pages.CannotPropose)) else ""
        context["problem"] = words or (CANNOT_CALL if not called else "Choose a trustee from the list.")
    except pages.HalfRecorded:
        log.warning("A nomination did not follow its office proposal.")
        context["problem"] = pages.HALF_RECORDED
    except (ValueError, DatabaseError) as error:
        log.warning("Nomination not recorded. %s", error)
        context["problem"] = pages.NOT_RECORDED
    if "problem" in context:
        return render(request, "core/election_nominate.html", context, status=409)
    response = HttpResponseRedirect(reverse("election_nominate", args=(org, office)) + "#nominated")
    response.status_code = 303
    return response
