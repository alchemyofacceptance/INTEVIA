"""Build Home's Waiting for you and Your discussions cards."""
# C1-644, the home page's two cards (HG capture C of 2 Dec 2026; owed row C1-644 (2) and (3)).
# Nothing here reads a record itself. Every Board or other Circle, Topic, title, count and own state comes from the
# readers the discussion page and the Topic page already use, under their own checks, so a card can hold only what those pages
# would show this reader. A Board or organisation that refuses the reader part-way contributes nothing.
import logging

from django.db import transaction
from django.urls import reverse

from core import application_office, application_personal, home_answers, vote_words
from core.circle_recovery import home_offices
from core.class_changes import changes
from core.coordinator_waiting import FAILURE, TEACHING_FAILURE, home_work, not_this_time, offers_ended
from core.organisation_recovery import home_offers
from core.paging import page_list
from core.ui import TOPIC_TYPES, vote_status_line
from src.intevia.services import _draft_snapshot, cq, discussion, discussion_posts, member_navigation

WAITING_EMPTY = "Nothing is waiting for you."
DISCUSSIONS_EMPTY = "No discussions yet. Topics you start or reply to, and Suggestions in Boards you sit on, appear here."
NOT_CONFIRMED = "You have not confirmed yet"
ANSWER_NEEDED = "Your answer is still needed"
# What marking a Suggestion prepared leads to, by the product's own preview of that act.
PREPARE_LINES = {"CLARITY": "Mark it prepared to start Clarity", "VOTING": "Mark it prepared to open voting"}
PREPARE_LINE = "Mark it prepared"
# HG capture AC (3 Dec 2026, option C): a paused or ended vote says why, in the Topic page's own terms.
RECOVERY_LINES = {"PAUSED": "Voting paused · Coordinator being restored", "ENDED": "Voting ended · Organisation closed"}
BOARD_LABEL = "Board"
# Where a Circle's own name cannot be read for this reader.
CIRCLE_LABEL = "Circle"
GROUPS = (("SUGGESTION", "Suggestions"), ("QUESTION", "Questions"), ("TOPIC", "Topics"))
# "Waiting for you" is grouped by stage, in this order (HG capture N of 2 Dec 2026).
STAGES = (("PREPARATION", "Preparation"), ("CLARITY", "Clarity"), ("VOTING", "Voting"))
STAGE_CODES = tuple(code for code, _ in STAGES)
LIVE = ("CLARITY", "VOTING")
logger = logging.getLogger(__name__)


def clarity_count_line(confirmed, eligible):
    return f"{confirmed} of {eligible} are clear"


def vote_count_line(answered, eligible):
    return f"{answered} of {eligible} answered"


def due_line(deadline):
    return f"Due {deadline.day} {deadline:%B %Y}"


def _vote_state(panel):
    # From the Topic page's own vote read: the status line for "Your discussions", and, where the product would
    # accept this reader's action now, the line for "Waiting for you" (the group's heading names the stage).
    state = {"status": None, "waiting": None, "deadline": None}
    # An election is listed without a status and never waits (HG capture L of 2 Dec 2026, point 5; owed row C1-289).
    if not panel or panel.get("election"):
        return state
    phase, deadline = panel.get("phase"), panel.get("deadline")
    if phase == "PREPARATION":
        # "Your discussions" names the stage and its deadline while it runs, as the Topic page does for this reader.
        if deadline and panel.get("read_at") and panel["read_at"] < deadline:
            state.update(status="Preparation · " + due_line(deadline), deadline=deadline)
        # It waits only on the author, and only while the product's own check admits "mark prepared" (its preview is present).
        # Where a Coordinator without a seat asked, no author can, and it waits on every trustee who may (direction 843).
        if (panel.get("is_author") or panel.get("any_trustee_prepares")) and panel.get("confirmation"):
            line = PREPARE_LINES.get(panel["confirmation"].get("destination"), PREPARE_LINE)
            state.update(waiting=line + (" · " + due_line(deadline) if deadline else ""), deadline=deadline)
    elif phase == "CLARITY" and panel.get("count"):
        figures = panel["count"]
        if panel.get("board_clarity"):
            count = f"{figures['confirmed']} of {figures['board_total']} trustees are clear"
        else:
            count = clarity_count_line(figures["confirmed"], figures["eligible"])
        state.update(status="Clarity · " + count, deadline=deadline)
        if panel.get("confirm_version") and not panel.get("own_clear"):
            state["waiting"] = count + " · " + NOT_CONFIRMED
    elif phase == "VOTING" and panel.get("ballot") and deadline:
        ballot = panel["ballot"]
        if ballot.get("recovery") in RECOVERY_LINES:
            state["status"] = RECOVERY_LINES[ballot["recovery"]]
            return state
        if panel["read_at"] >= deadline or ballot.get("resumed"):
            state["status"] = "Voting closed · Result pending"
            return state
        state.update(status=vote_status_line(ballot["answered"], ballot["eligible"]), deadline=deadline)
        if ballot.get("may_answer") and ballot.get("own_answer") is None:
            state["waiting"] = vote_count_line(ballot["answered"], ballot["eligible"]) + " · " + ANSWER_NEEDED
            state["ballot"] = ballot.get("ballot_uuid")
    return state


def _circle_names(credential, organism_uuid):
    # The names of this organisation's Circles as its member directory gives them to this reader.
    try:
        directory = member_navigation.member_navigation(credential=credential, organism_uuid=organism_uuid,
                                                        include_offices=False)
    except member_navigation.NavigationUnavailable:
        return {}
    return {row["circle_uuid"]: row.get("full_name") or row.get("short_label") for row in directory["circles"]}


def _board_items(credential, organism_uuid, circle_uuid, kept=None):
    # kept: each organisation's own name and its Circles' names, held by the caller, so that each is read once.
    kept = {} if kept is None else kept
    scope = {"credential": credential, "organism_uuid": organism_uuid, "circle_uuid": circle_uuid}
    if ("name", organism_uuid) not in kept:
        kept["name", organism_uuid] = member_navigation.member_organisation_name(
            credential=credential, organism_uuid=organism_uuid)
    name = kept["name", organism_uuid]
    # One read of the whole board: its categories, their Topics, and which of those with a title the reader posted in.
    listing = discussion_posts.board_topics(**scope, own=True)
    # Votes and Suggestions are the Board's alone. Any other Circle lists the reader's own Topics, by its name.
    is_board = listing["circle_kind"] == "GOVERNANCE"
    sits = is_board and not listing["reads_without_board_place"]
    rows = [row for topics in listing["topics"].values() for row in topics if row["title"] is not None]
    own = listing["own"]
    # His ruling 1a: Topics the reader started or replied to, plus every Suggestion in a Board the reader sits on.
    rows = [row for row in rows if row["thread_uuid"] in own or (sits and row["topic_type"] == "SUGGESTION")]
    if not rows:
        return []
    label = BOARD_LABEL
    if circle_uuid is None:
        label = "Members’ discussion"
    elif not is_board:
        if ("circles", organism_uuid) not in kept:
            kept["circles", organism_uuid] = _circle_names(credential, organism_uuid)
        label = kept["circles", organism_uuid].get(circle_uuid) or CIRCLE_LABEL
    live = (cq.board_live_suggestions(**scope)
            if is_board and any(row["topic_type"] == "SUGGESTION" for row in rows) else {})
    items = []
    for row in rows:
        thread = row["thread_uuid"]
        kind = row["topic_type"] if row["topic_type"] in TOPIC_TYPES else "TOPIC"
        if kind == "SUGGESTION" and not is_board:
            kind = "TOPIC"
        item = {"organism_uuid": organism_uuid, "organisation": name["full_name"] or name["short_label"],
                "circle_uuid": circle_uuid, "board": label, "thread_uuid": thread, "title": row["title"],
                "type": kind, "type_label": TOPIC_TYPES[kind], "started_at": row["created_at"],
                "url": reverse("discussion_topic", args=(organism_uuid, circle_uuid, thread)),
                "live": False, "stage": None, "status": None, "waiting": None, "deadline": None}
        if kind == "SUGGESTION" and thread in live:
            # In Preparation the read also asks the product's own preview of "mark prepared", as the Topic page does.
            panel = cq.board_topic_vote(**scope, thread_uuid=thread, preview_prepared=live[thread] == "PREPARATION")
            # Stage, order and waiting come only from what that read releases to this reader. A withheld panel, and
            # an election, give no stage: the title is listed in ordinary start order with no line.
            released = panel.get("phase") if panel and not panel.get("election") else None
            if released in STAGE_CODES:
                state = _vote_state(panel)
                live_now = released in LIVE and (released != "VOTING" or state["deadline"] is not None)
                item.update(state, live=live_now, stage=released)
        items.append(item)
    return items


def cards(credential):
    try:
        boards = discussion_posts.visible_boards(credential=credential, for_home=True)
    except discussion.DiscussionUnavailable:
        boards = []
    items, kept = [], {}
    for board in boards:
        try:
            with transaction.atomic():
                items.extend(_board_items(credential, board["organism_uuid"], board["circle_uuid"], kept))
        except (discussion.DiscussionUnavailable, member_navigation.NavigationUnavailable):
            continue
    vote_words.retitle(items)
    # "Waiting for you": one card across all organisations, grouped by stage; soonest deadline first in each group,
    # an item whose stage carries no deadline after them. A group with nothing in it is not written.
    waiting = []
    for stage, label in STAGES:
        members = [dict(item, url=item["url"] + "#vote") for item in items if item["waiting"] and item["stage"] == stage]
        members.sort(key=lambda item: (item["deadline"] is None, item["deadline"].timestamp() if item["deadline"] else 0,
                                       item["organisation"].casefold(), item["title"].casefold()))
        if members:
            waiting.append({"stage": stage, "label": label, "count": len(members), "items": members})
    organisations = {}
    for item in items:
        entry = organisations.setdefault(item["organism_uuid"], {"organism_uuid": item["organism_uuid"],
                                                                 "name": item["organisation"], "items": []})
        entry["items"].append(item)
    listed = []
    for entry in sorted(organisations.values(), key=lambda entry: entry["name"].casefold()):
        groups = []
        for kind, label in GROUPS:
            members = sorted((item for item in entry["items"] if item["type"] == kind),
                             key=lambda item: item["started_at"], reverse=True)
            # Suggestions in Clarity or open voting first (a vote past its deadline is not); the sort is stable, so each half stays newest first.
            members.sort(key=lambda item: not item["live"])
            if members:
                groups.append({"type": kind, "label": label, "count": len(members), "items": members})
        listed.append({"organism_uuid": entry["organism_uuid"], "name": entry["name"], "groups": groups})
    return {"waiting": waiting, "waiting_empty": WAITING_EMPTY, "organisations": listed,
            "discussions_empty": DISCUSSIONS_EMPTY}


def cards_or_none(credential):
    # HG capture L of 2 Dec 2026, option A: if the cards cannot be read, the home page still works and shows one
    # quiet line in their place. The read runs in its own transaction, so a failure leaves the page's other reads
    # usable; it is logged with its cause, never shown. It locks nobody (_draft_snapshot.home_read, direction 248).
    try:
        with _draft_snapshot.home_read():
            return cards(credential)
    except Exception:
        logger.exception("The home page's discussion cards could not be read.")
        return None


def home_cards(request):
    """Build the Waiting for you and Your discussions cards.

    Read discussions, application work and Coordinator vacancies
    independently, so that a failure in one leaves the others shown.

    Discussions come from cards_or_none. Set discussions_failed to
    True exactly when it returns None; the keys it would have
    supplied are then absent. Keep any available discussion
    results. Leave Your discussions unchanged.

    Application work comes from waiting_for_you. Set
    applications_failure to its message, or None. Verified
    application rows can accompany a message. Add Applications to
    join after the discussion stages when there are application
    rows.

    Coordinator vacancies come from home_offers. Return its list
    as recoveries: one entry, holding a name and a url, for each
    admitted organisation in recovery whose Coordinator place is
    vacant, in name order. Each is shown as a separate card. Set
    recovery_failed to True when home_offers reports that a
    vacancy could not be read; the entries it did read are still
    returned.

    Circle Coordinator offices come from home_offices. Return its
    list as circle_offices, one card for each office this person
    can do something about, and set circle_offices_failed when
    one could not be read.

    Page each waiting group separately. Use its lower-case stage
    code followed by _page and _size. Keep the last supplied value
    for each such key belonging to a group present here. Carry no
    other query parameters. Each group's links retain the other
    groups' choices. For each group return the current page of
    items, the full group count and its paging.

    Return waiting_empty, the words shown when nothing is waiting.
    """
    discussions = cards_or_none(request.user)
    applications, failure = application_office.waiting_for_you(request)
    offers, recovery_failed = home_offers(request)
    personal_applications, personal_failure = application_personal.home_rows(request)
    offices, offices_failed = home_offices(request)
    try:
        # Home stands without this row if its read fails.
        with transaction.atomic():
            from core import first_business
            first = first_business.home(request)
    except Exception:
        logger.exception("The Board's first business could not be read for the home page.")
        first = []
    circle_work, circle_work_failed = home_work(request)
    answered, answered_failed = not_this_time(request)
    ended, ended_failed = offers_ended(request)
    changed, changed_failed = changes(request)
    groups = list(discussions["waiting"]) if discussions is not None else []
    if applications:
        groups.append({"stage": "APPLICATIONS", "label": "Applications to join",
                       "applications": True, "items": applications})
    from core import circle_events
    from src.intevia.services.clock import database_now

    events_failed = False
    reader = getattr(request, "intevia_identity", None)
    if getattr(reader, "pk", None) and reader.credential_id == request.user.pk:
        try:
            with _draft_snapshot.home_read():
                events = circle_events.waiting(reader, database_now())
            if events:
                groups.append(dict(stage="EVENTS", label="Events", items=events, events=True))
        except Exception as exc:
            logging.getLogger(__name__).warning("Home could not read events. %s", type(exc).__name__)
            events_failed = True
    groups.extend(circle_work)

    query = {}
    for group in groups:
        prefix = group["stage"].lower()
        for key in (prefix + "_page", prefix + "_size"):
            if key in request.GET:
                query[key] = request.GET[key]
    waiting = []
    for group in groups:
        prefix = group["stage"].lower()
        page = page_list(group["items"], query, page_key=prefix + "_page", size_key=prefix + "_size",
                         anchor="waiting-" + prefix, label=group["label"])
        waiting.append(dict(group, items=page["rows"], count=page["total"], paging=page))
    return {**(discussions or {}), "waiting": waiting, "events_failed": events_failed, "waiting_empty": WAITING_EMPTY,
            "recoveries": offers, "recovery_failed": recovery_failed,
            "circle_offices": offices, "circle_offices_failed": offices_failed,
            "first_business": first,
            "offers_answered": answered, "offers_ended": ended, "classes_changed": changed,
            "teaching_failure": TEACHING_FAILURE if answered_failed or ended_failed or changed_failed else None,
            "circle_work_failure": FAILURE if circle_work_failed else None,
            "discussions_failed": discussions is None, "applications_failure": failure,
            "personal_applications": personal_applications, "personal_applications_failure": personal_failure,
            **home_answers.home_rows(request)}
