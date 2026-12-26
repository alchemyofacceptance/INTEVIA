"""Nominate for a Board office, from the Board's page.

Any trustee presses one button and chooses a trustee, themselves included. The first name
opens the election and the later ones add to it, by main's own acts (core/election_pages.py):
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
               "Any trustee can press Nominate first.")
NOT_READY = "An election cannot be called for this office yet."


def trustees(circle_uuid):
    """The people who can be nominated: each has a place on this Board now, is an active member of the organisation
    and has an account that can be used. One row for each, by name: person, membership and shown name."""
    return discussion._rows(f"""
        SELECT p.identity_id AS person, m.membership_uuid, {shown_name_sql("p.id")} AS name
          FROM public.core_circleparticipation t JOIN public.core_circle c ON c.id=t.circle_id
          JOIN public.core_organismmembership m ON m.id=t.membership_id
          JOIN public.core_identity p ON p.id=m.identity_id JOIN public.auth_user u ON u.id=p.credential_id
         WHERE c.circle_uuid=%s AND p.access_state='active' AND u.is_active AND t.effective_at<=public.intevia_clock_statement()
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
    """The office, the Board, the election for it if one is open, and the latest one called for it. The two elections
    are one reading: the slate, the marks in the form and what the page says all follow from it (finding 59)."""
    from src.intevia.services.office_record import office_record

    record = office_record(credential=request.user, organism_uuid=org, office_definition_uuid=office)
    facts = record["office"]
    directory = member_navigation.member_navigation(credential=request.user, organism_uuid=org)
    board = next((c for c in directory["circles"] if c["kind"] == "GOVERNANCE"), None)
    if not facts.get("code") or board is None:
        raise discussion.DiscussionUnavailable()
    circle = board["circle_uuid"]
    called, latest = election_pages.calls(credential=request.user, organism_uuid=org, code=facts["code"])
    election = called and election_pages.nominations(credential=request.user, organism_uuid=org,
                                                     thread_uuid=called["thread_uuid"], circle_uuid=circle)
    vacant = any(term["state"] == "vacant" for term in record["tenure"])
    return directory, facts | {"vacant": vacant}, circle, called, election, latest


NONE_OPEN = "none"
FROM_THE_LIST = "Choose a trustee from the list."
GONE = "The person you chose cannot be chosen now. No name was added."


class Changed(Exception):
    """Raised when a nomination is pressed on a form drawn for another election than the one that stands now. The
    press adds no name, and the page is shown again as things are."""


def _still(seen, last, called, latest, key):
    """Refuse a form drawn for another election (findings 43 and 54). ``seen`` and ``last`` came from the browser: they
    are only compared with ``called``, the election the server itself finds open for this Board's office, and
    ``latest``, the last one called for it, finished or not. Neither is ever used to find an election."""
    now = str(called["thread_uuid"]) if called else NONE_OPEN
    mine = uuid5(key, "thread")
    if seen == NONE_OPEN and now == str(mine):
        return  # This press again: the election open now is the one it opened.
    if seen != now or last != str(latest or NONE_OPEN) or not called and discussion._rows(
            "SELECT 1 FROM public.core_cqact WHERE thread_uuid=%s AND operation='INITIATE'", [mine]):
        raise Changed()


def what_changed(seen, last, called, vacant, usable):
    """The words for a press that came from a page out of date: what happened since, that no name was added, and what
    pressing again would do. ``seen`` and ``last`` are the open election and the latest one that the page was drawn
    with. ``called`` is the election open now, ``vacant`` whether the office is empty, and ``usable`` whether the
    chosen name can still be chosen."""
    lost = "" if usable else " The name you chose is on the list already, or cannot be chosen now."
    if seen == NONE_OPEN and called:
        return ("The election for this office was opened while your page was open. No name was added by your press."
                + (lost or " Read the list, then press again to add the name you chose."))
    stale = "This page was not up to date. No name was added. Read it again, then press."
    for value in (seen, last):
        if value != NONE_OPEN:
            try:
                UUID(value)
            except ValueError:
                return stale
    if seen == NONE_OPEN:
        # No election was open when the page was drawn, and none is now: one was held in between.
        held = "An election for this office was held while your page was open, and it has ended. No name was added."
        return f"{held} If you press again, a new election opens." if vacant else f"{held} The office is held."
    ended = "The election your page was opened for has ended"
    if called:
        return (f"{ended}, and another is open. No name was added.{lost} Read the list, then press again to nominate in the "
                "election that is open now.")
    return (f"{ended}. No name was added. If you press again, a new election opens." if vacant else
            f"{ended}, and the office is held. No name was added.")


def _press(request, org, office, key, facts, circle, called, latest, seen, last):
    """Add this nomination to the election the form was drawn for, or open the election with it if none was open.

    Main's office command takes its own top-level transaction and cannot join another (direction 173). So where a
    person puts their own name forward, the office's proposal goes first and alone. Then one transaction holds the
    rest: the Topic, its election and the first name together, or none of them (finding 46). A press that stops after
    the proposal has opened nothing, and the next press finds the proposal: it is not made twice.
    """
    here = dict(credential=request.user, organism_uuid=org)
    _still(seen, last, called, latest, key)
    thread = called["thread_uuid"] if called else uuid5(key, "thread")
    scope = here | dict(circle_uuid=circle, thread_uuid=thread)

    def still():
        # Asked again under the organisation's lock, in the transaction that writes.
        _still(seen, last, *election_pages.one_at_a_time(**here, code=facts["code"]), key)

    if called:
        return pages._nominate(request, scope, key, election_pages.nominations(**scope), still)
    context, citation, category = pages._context(request, org, office)
    if "refused" in context:
        raise discussion.DiscussionRefused(code="form")
    plan = election_pages.plan(**here, circle_uuid=circle, proposal=elections.attachment(organism_uuid=org, **citation))["plan"]
    role = discussion._rows("SELECT role_uuid FROM public.core_organismroledefinition WHERE id=%s", [plan.get("role_id")])
    first = {"plan": plan, "people": trustees(circle), "rows": [], "reader": request.intevia_identity.identity_id,
             "role": role[0]["role_uuid"] if role else None}

    def opening():
        still()
        topic = discussion_posts.start_topic(
            **scope, category_uuid=category, post_uuid=uuid5(key, "post"), request_uuid=uuid5(key, "topic"),
            title=context["title"], markdown=f"Nominations for {facts['label']} are open. "
            "The Board's page has the button, and says who can nominate.", topic_type="SUGGESTION")
        elections.call(**scope, **citation, request_uuid=uuid5(key, "election-call"), version_uuid=topic["version"])

    return pages._nominate(request, scope, key, first, opening, opened=False)


@personal_response
@login_required(login_url="login")
@require_http_methods(["GET", "HEAD", "POST"])
def nominate(request, org, office):
    """The page where a trustee is nominated for an office, and the press on it. A press from a form drawn for another
    election adds no name: the page comes back and says what changed."""
    try:
        return _page(request, org, office)
    except Changed:
        return _page(request, org, office, changed=True)


def _page(request, org, office, changed=False, problem=""):
    """The page, or the press on it. ``changed`` or ``problem``: a press was turned away, and nothing is pressed
    again. The page is read and shown afresh, so that it offers only who can be chosen now (finding 55)."""
    posting = request.method == "POST"
    seen, last = request.POST.get("seen", ""), request.POST.get("last", "")
    try:
        directory, facts, circle, called, election, latest = _read(request, org, office)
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
    cannot = pages.cannot(may, called=bool(called))
    route = election["plan"].get("nomination") if election else None
    if route is None and proposal:
        try:
            route = election_pages.plan(credential=request.user, organism_uuid=org, circle_uuid=circle,
                                        proposal=proposal)["plan"].get("nomination")
        except (discussion.DiscussionUnavailable, discussion.DiscussionRefused, DatabaseError, KeyError):
            route = None
    # Who may name somebody else is the organisation's own election rule: anybody under A, else the Board's
    # Coordinator. A nomination of another carries the person alone, and the nominee's own acceptance makes the
    # office's record, so no office of the organisation is asked for (direction 192, migrations 0254 and 0255).
    others = route == "A" or (election["holds_office"] if election else may["calls"])
    own_name_why, way = "", None
    if not cannot and not others:
        people = [row for row in people if row["person"] == reader] if route in ("A", "C") else []
        who = pages._names(may["board_coordinators"])
        own_name_why = pages.ONLY_BOARD_NOMINATES + (f" Ask {who}." if who else "")
        if not who:
            part = pages.chairs_part(request.user, org, circle)
            if part and not part["who"]:  # Nobody can, so nobody is named: the way on is a Chair.
                own_name_why = f"{pages.ONLY_BOARD_NOMINATES} {part['sentence']}"
                way = part["way"] if part["way"]["url"] != request.path else None
        if not people and not (route in ("A", "C") and reader in there):
            cannot = [own_name_why]
    context = {
        "organisation": directory["organisation"], "home": reverse("organisation_home", args=(org,)),
        "cannot": cannot, "own_name_only": not others and not cannot, "own_name_why": own_name_why, "way": way,
        "lede": pages.LEDES.get(route, "A trustee is nominated here."),
        "board_url": board_url, "office": facts, "people": people, "rows": rows,
        "closes": election["deadline"] if open_ else None, "closed": bool(election) and not open_,
        "second": bool(election) and bool(election["plan"].get("second")),
        "not_seconded": pages.NOT_SECONDED if any(row.get("second") == "missing" for row in rows) else "",
        "topic_url": reverse("discussion_topic", args=(org, circle, called["thread_uuid"])) + "#vote" if called else None,
        "action": reverse("election_nominate", args=(org, office)), "key": uuid4() if changed else request.POST.get("key") or uuid4(),
        "last": latest or NONE_OPEN,
        "seen": called["thread_uuid"] if called else NONE_OPEN,
        "chosen": request.POST.get("person", ""), "statement": request.POST.get("statement", ""),
    }
    if changed or problem:
        # Words written for one person never move to another: nobody is chosen where the chosen name cannot be.
        gone = context["chosen"] not in {str(person["person"]) for person in people}
        context["choose_again"] = gone
        context["problem"] = problem or what_changed(seen, last, called, facts["vacant"], not gone)
        if gone and context["chosen"] and problem in (CANNOT_CALL, FROM_THE_LIST):
            context["problem"] = GONE  # Neither sentence is the reason, or the way on, where the person has gone.
        if gone and context["statement"].strip():
            context["problem"] += " Read your words again before you press: you may have written them for somebody else."
        return render(request, "core/election_nominate.html", context, status=409)
    if not posting:
        return render(request, "core/election_nominate.html", context)
    if cannot:
        return _page(request, org, office, problem=cannot[0])
    words = ""
    try:
        key = UUID(request.POST.get("key", ""))
        try:
            _press(request, org, office, key, facts, circle, called, latest, seen, last)
        except IntegrityError as error:
            cq.translate_refusal(error)
    except discussion.DiscussionUnavailable:
        words = NOT_READY if not called else discussion.UNAVAILABLE
    except discussion.DiscussionRefused as refused:
        said = str(refused) if isinstance(refused, (cq.CQRefused, pages.CannotPropose)) else ""
        words = said or (CANNOT_CALL if not called else FROM_THE_LIST)
    except pages.HalfRecorded:
        log.warning("A nomination did not follow its office proposal.")
        words = pages.HALF_RECORDED
    except (ValueError, DatabaseError) as error:
        log.warning("Nomination not recorded. %s", error)
        words = pages.NOT_RECORDED
    if words:
        return _page(request, org, office, problem=words)
    response = HttpResponseRedirect(reverse("election_nominate", args=(org, office)) + "#nominated")
    response.status_code = 303
    return response
