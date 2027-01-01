"""Read a Circle's discussion, the Board's included, with the grants of the signed-in reader."""
import logging
from datetime import timedelta, timezone
from urllib.parse import urlencode

from django.contrib.auth.decorators import login_required
from django.db import DatabaseError, transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.crypto import salted_hmac
from django.utils.dateparse import parse_datetime
from django.views.decorators.http import require_safe

from core import announcements
from core.cache import personal_response
from core.paging import page_list
from src.intevia.services.decision_words import board_result_lines, empty_vote, trustee_lines
from core.vote_tests import outcome_word, result_tests
from core.ui import INSUFFICIENT_PARTICIPATION, TOPIC_TYPES, danger_card, own_answer_card, result_ring, vote_status_line
from src.intevia.services import cq, cq_reads, discussion, discussion_posts, first_laws, library_laws, member_navigation, topic_subjects

log = logging.getLogger(__name__)


def _current_policy_link(credential, org, resource):
    try:
        laws = library_laws.our_laws(credential=credential, organism_uuid=org)["laws"]
    except library_laws.LawReadUnavailable:
        return None
    for law in laws:
        if (law["resource"] == resource and law["issuer"] == org
                and law["scope_kind"] == "LIVING_ORGANISM" and law["class_name"] == "POLICY"):
            return reverse("organisation_law_version", args=(org, law["binding"], law["version_number"]))
    return None


def discussion_words(kind):
    # Votes, Suggestions and the Board's own words belong to the Board's discussion alone.
    if kind is None:
        return {"governance_board": False, "members_discussion": True,
                "circle_word": "Members’ discussion", "discussion_name": "Members’ discussion"}
    board = kind == "GOVERNANCE"
    return {"governance_board": board, "circle_word": "Board" if board else "Circle",
            "discussion_name": "Board discussion" if board else "Circle discussion"}


@transaction.atomic
def _read_page(credential, org, circle, thread):
    scope = {"credential": credential, "organism_uuid": org, "circle_uuid": circle}
    # The list of Topics is read with the categories, once for the whole discussion.
    listing = discussion_posts.board_topics(**scope) if thread is None else discussion.board_categories(**scope)
    categories = listing["categories"]
    context = {"board_org": org, "board_circle": circle, **discussion_words(listing["circle_kind"]),
               "reads_without_board_place": listing["reads_without_board_place"]}
    is_board = context["governance_board"]
    pinned_office = None
    if thread is None:
        # Count only, for every open vote on this Board, in one statement.
        open_votes = cq.board_open_vote_counts(**scope) if is_board else {}
        for category in categories:
            rows = listing["topics"][category["category_uuid"]]
            category["topics"] = [row for row in rows if row["title"] is not None]
            for row in category["topics"]:
                count = open_votes.get(row["thread_uuid"])
                if count:
                    row["vote_status"] = vote_status_line(count["answered"], count["eligible"])
        from core import vote_words
        vote_words.retitle([row for category in categories for row in category["topics"]])
        context["categories"] = categories
        if context.get("members_discussion"):
            context["member_can_write"] = any(category["can_reply"] for category in categories)
            from core.discussion_forms import VOTE_REASONS
            context["member_read_reason"] = (VOTE_REASONS["CQ_RESTRICTED"]
                                             if listing["member_state"] in ("RESTRICTED", "SUSPENDED")
                                             else "The categories here are open for reading.")
        template = "core/board_discussion.html"
    else:
        detail = discussion_posts.read_thread(**scope, thread_uuid=thread)
        topic = detail["topic"]
        if topic["title"] is None:
            raise discussion.DiscussionUnavailable()
        from core import vote_words
        vote_words.retitle([topic])
        category = next((row for row in categories if row["category_uuid"] == topic["category_uuid"]), None)
        if category is None:
            raise discussion.DiscussionUnavailable()
        pinned_office = topic.get("office_definition_uuid")
        posts = detail["posts"]
        for post in posts:
            if is_board and post.get("post_type") == "GROUP_GAZE" and not post["hidden"]:
                if post.get("count"):
                    post["time_word"], post["time_at"] = result_time(
                        post["count"]["kind"], post.get("effective_at"), post.get("recorded_at"), post.get("disposition"))
                # A released post may link only to a result independently released to this reader.
                try:
                    released = cq_reads.result_post(**scope, thread_uuid=thread, result_uuid=post["post_uuid"],
                                                    governance_only=True, tally=True)
                except discussion.DiscussionUnavailable:
                    continue
                post["result_url"] = reverse("discussion_result", args=(org, circle, thread, post["post_uuid"]))
                # The closed vote's ring is drawn only from a result released to this reader (part PB-5).
                post["tally"] = released.get("tally")
                post["settled_policy"] = released.get("settled_policy")
        context.update(topic=topic, category=category, posts=posts)
        if is_board and topic.get("topic_type") == "SUGGESTION" and posts and not posts[0].get("hidden"):
            from src.intevia.services import bundled_ballots
            divided = bundled_ballots.division(thread)
            if divided:
                context["division"] = dict(divided)
                context["divided_parent"] = divided["parent"] == thread
                for relation in (("policy_child","payment_child") if context["divided_parent"] else ("parent",)):
                    try:
                        target = discussion_posts.read_thread(**scope, thread_uuid=divided[relation])
                    except discussion.DiscussionUnavailable:
                        target = {}
                    if not target.get("posts") or target["posts"][0].get("hidden"):
                        context["division"][relation] = None
        if is_board and topic.get("topic_type") == "SUGGESTION" and posts and not posts[0].get("hidden") and category.get("can_start_topic"):
            from core.law_pages import policy_display_parts
            from src.intevia.services.policy_proposals import topic_instrument
            instrument = topic_instrument(credential, org, circle, thread)
            if not instrument:
                from src.intevia.services import bundled_ballots, policy_proposals
                try:
                    writer, writer_board = policy_proposals._admit(credential, org, circle, thread, None)
                except discussion.DiscussionUnavailable:
                    pass
                else:
                    divided = context.get("division")
                    pair = bundled_ballots.current(writer, writer_board, thread)
                    if pair:
                        pair["law_url"] = _current_policy_link(credential, org, pair["policy_resource"])
                        context["pair"] = pair
                        if divided:
                            pair["editable"] = False
                        elif bundled_ballots.can_split(thread, writer):
                            context["split_url"] = reverse("bundle_split",args=(org,circle,thread))
                        if pair["policy_words"]:
                            pair["clauses"] = policy_display_parts(credential, org, pair["policy_words"])
                    else:
                        from core import independent_pages
                        from src.intevia.services import independent_suggestions
                        part = independent_suggestions.read(writer,writer_board,thread)
                        if part:
                            context["independent"] = independent_pages.present(part,credential,org,circle)
                    if not (divided or pair or context.get("independent")) and bundled_ballots.payment_preview(writer_board, thread):
                        context["bundle_url"] = reverse("bundle_policy", args=(org, circle, thread))
            if instrument:
                context["instrument"] = instrument
                if instrument["own"]:
                    instrument["parts"] = policy_display_parts(credential, org, instrument["own_wording"])
                context["alternative_url"] = reverse("alternative_policy_suggestion", args=(org, circle, thread))
        for post in posts:
            proof = post.get("authority_source") or {}
            if proof.get("kind") == "CARE_GUIDANCE":
                post["care_guidance"] = True
                if not posts[0].get("hidden") and not post.get("hidden") and post.get("markdown") is not None:
                    post["care_card"] = _care_card(scope, thread, post, context.get("bundle_url"))
        # The reader's own posts and the time, for the edit controls (part PB-4). Read here, with the
        # rest of the page's reads, so that building the page from this context reads nothing more.
        context["edit_state"] = discussion_posts.edit_standing(**scope, thread_uuid=thread)
        template = "core/discussion_topic.html"

    # A Board crumb has its own grant. Losing the parent link does not erase a released Topic.
    try:
        directory = member_navigation.member_navigation(credential=credential, organism_uuid=org, office_pin=pinned_office,
                                                        include_offices=False)
    except member_navigation.NavigationUnavailable:
        pass
    else:
        context["organisation"] = directory["organisation"]
        context["circle"] = next((row for row in directory["circles"] if row["circle_uuid"] == circle), None)
        if pinned_office is not None:
            context["office"] = directory.get("linked_office")
    return template, context


def _care_card(scope, thread, post, bundle_url=None):
    from src.intevia.services import care_discussion

    org = scope["organism_uuid"]
    if post["authority_source"]["event"] in ("PAYMENT_GAP", "OFFER_ACCEPTED"):
        card = care_discussion.payment_card(scope["credential"], org, thread, post["post_uuid"])
        card["label"] = "Observation"
        if post["version_number"] == 1:
            card["past_offer"] = bool(card.pop("accepted_at", None))
        if bundle_url and post["version_number"] == 1 and card.get("enabled") and card.get("still_current"):
            card["offer_url"] = bundle_url + "?" + urlencode({
                "policy": card["binding_uuid"], "offer": post["post_uuid"],
            })
        return card
    return care_discussion.followup_card(scope, thread, post["post_uuid"])


@personal_response
@login_required(login_url="login")
@require_safe
@transaction.atomic
def care_version(request, org, circle, thread, post, version):
    """A native post version, released again at this address and without any action."""
    scope = dict(credential=request.user, organism_uuid=org, circle_uuid=circle)
    try:
        detail = discussion_posts.read_thread(**scope, thread_uuid=thread)
        if not detail["topic"]["title"] or not detail["posts"] or detail["posts"][0]["hidden"]:
            raise discussion.DiscussionUnavailable()
        history = discussion_posts.post_history(**scope, post_uuid=post)
        row = next((r for r in history if r["version_number"] == version and r["thread_uuid"] == thread
                    and not r["hidden"] and r["markdown"] is not None
                    and (r["authority_source"] or {}).get("kind") == "CARE_GUIDANCE"), None)
        if row is None:
            raise discussion.DiscussionUnavailable()
        row["care_card"] = _care_card(scope, thread, row)
        from core import vote_words
        vote_words.retitle([detail["topic"]])
    except discussion.DiscussionUnavailable:
        return render(request, "core/discussion_unavailable.html",
                      {"back_organisation": _back_organisation(request.user, org)}, status=404)
    return render(request, "core/care_version.html", {
        "library_org": org, "board_org": org, "board_circle": circle, "topic": detail["topic"], "post": row,
        "versions": [r["version_number"] for r in history if not r["hidden"] and r["markdown"] is not None],
    })


# The body whose members a Board vote's ring counts. These pages read the Board's discussion only.
RING_ELECTORATE = "Board members"


def _closed_vote_ring(context):
    """Once the Board's vote has a recorded result, give the vote section that result's ring.

    The ring is the result's own: the tally ``_read_page`` read for the result post this ballot
    produced, with the grants of this reader. A reader the result is not released to has no tally
    and receives no ring. This reads nothing itself.
    """
    vote = context.get("vote")
    if not vote or vote.get("phase") != "RESULT" or vote.get("ballot_uuid") is None:
        return
    ballot = str(vote["ballot_uuid"])
    post = next((row for row in reversed(context["posts"]) if row.get("post_type") == "GROUP_GAZE"
                 and not row["hidden"] and row.get("ballot") == ballot), None)
    if post is None:
        return
    count = post.get("count") or {}
    kind = count.get("kind")
    if vote.get("outcome") == kind and "qualified" in count and kind in ("NOT_QUALIFIED_TIE", "NO_DECISION_FEWER_THAN_THREE"):
        from core.discussion_vote import casting_note, vote_line
        vote["line"] = vote_line(vote, count)
        if (kind == "NOT_QUALIFIED_TIE" and "meeting_present" not in count
                and not empty_vote(count) and vote.get("body_kind") == "BOARD"):
            vote["casting_note"] = casting_note(context["board_org"])
    if vote.get("election"):
        return
    if vote.get("danger"):
        # The red card's second sentence, from this result's own counts.
        vote["danger"] = danger_card(post.get("count"), RING_ELECTORATE)
    if post.get("tally"):
        label = RING_ELECTORATE
        if "board_total" in (post.get("count") or {}):
            label = "trustees who could vote"
            vote["trustees"] = trustee_lines(post["count"]["board_total"], post["count"]["eligible"], closed=True)
        vote["ring"] = result_ring(post["tally"], label)


def _back_organisation(credential, org):
    """Name the address's organisation only to a reader admitted to it (capture AI); otherwise None."""
    try:
        return member_navigation.member_organisation_name(credential=credential, organism_uuid=org)
    except member_navigation.NavigationUnavailable:
        return None


def group_forum(categories, query):
    address = query.copy()
    pending = []
    for category in categories:
        groups = category["groups"] = []
        for kind, singular in TOPIC_TYPES.items():
            rows = [topic for topic in category["topics"] if topic["topic_type"] == kind]
            if not rows:
                continue
            anchor = f'group-{category["category_uuid"]}-{kind.lower()}'
            group = {"label": singular + "s", "count": f"{len(rows):,}"}
            groups.append(group)
            # A shared link carries the other groups' sizes, including an explicit default.
            if len(rows) > 10:
                address.setdefault(anchor + "-size", "10")
            pending.append((group, rows, anchor))
    for group, rows, anchor in pending:
        group["paging"] = page_list(rows, address, page_key=anchor + "-page", size_key=anchor + "-size",
                                    anchor=anchor, label=group["label"])


def _vote_display_constraints(context, found, thread):
    """Use the edit service's read-only checks before making claims about fixed words."""
    vote = context.get("vote")
    if not vote:
        return
    vote["settings_preparation"] = bool(found and found.get("kind") == "SETTINGS")
    # Unread is fixed: no sentence may promise an edit that was not checked (direction 488).
    vote["fixed_wording"] = True
    # Only these two states show a sentence that promises an edit. Every other Topic page reads nothing more.
    if not (vote.get("editable_wording") or vote.get("confirmation")):
        return
    opening = next((post for post in context.get("posts", []) if post.get("post_number") == 1), None)
    if not opening or opening.get("markdown") is None or not opening.get("post_uuid"):
        return
    from core import vote_words
    try:
        vote["fixed_wording"] = bool(
            (found and (found.get("kind") == "ELECTION" or vote_words._data(found, opening["markdown"])))
            or context.get("pair") or context.get("independent") or context.get("division")
            or discussion_posts.seat_vote_words(thread, opening["post_uuid"])
            or opening.get("chair_appointment_vote")
            or discussion_posts.review_vote_words(thread, opening["post_uuid"])
            or discussion_posts.law_vote_words(thread, opening["post_uuid"]))
    except DatabaseError:
        vote["fixed_wording"] = True


def _page(request, org, circle, thread=None):
    try:
        template, context = _read_page(request.user, org, circle, thread)
    except discussion.DiscussionUnavailable:
        return render(request, "core/discussion_unavailable.html",
                      {"back_organisation": _back_organisation(request.user, org)}, status=404)
    if thread is not None:
        from core.discussion_forms import issue_form, reply_gate
        if circle is None and context["category"].get("can_moderate"):
            for post in context["posts"]:
                if not post.get("hidden") and post.get("version_uuid"):
                    post["hide_command"] = issue_form(request, "hide:" + str(post["post_uuid"]), org, None,
                                                      thread=thread, version=post["version_uuid"])
        if "meeting" in request.GET and context.get("governance_board"):
            from core.board_meeting_pages import meeting_return
            try:
                _, context["meeting_return_url"] = meeting_return(request, org, circle, request.GET["meeting"])
            except Http404:
                pass
        if context.get("instrument"):
            if context["instrument"]["own"] and not context["instrument"]["reason"]:
                context["withdraw_review"] = issue_form(request, "withdraw_policy", org, circle, thread=thread)
        from core.independent_pages import settlement_card
        for post in context["posts"]:
            if post.get("settled_policy"):
                post["settlement"] = settlement_card(request, org, circle, thread, post["post_uuid"], post["settled_policy"])
        independent = context.get("independent")
        if independent:
            from core import independent_pages
            independent_pages.commands(request,independent,org,circle,thread)
        from core import collective_voice_pages as voice_pages
        voice_pages.link_back(thread, context)
        show_vote = (bool(independent["phase"]) if independent else not context.get("division"))
        # Every page read says which it is. Only a Circle that says it is not the Board loses the vote.
        if (context.get("governance_board", True) and context["topic"].get("topic_type") == "SUGGESTION" and show_vote
                and not (context.get("instrument") or {}).get("reason")):
            from core import discussion_vote
            try:
                from core import meeting_history
                with transaction.atomic():
                    context["meeting_returns"] = meeting_history.read(
                        credential=request.user, organism_uuid=org, circle_uuid=circle, thread_uuid=thread,
                        returns_only=True)
                    context["vote"] = discussion_vote.panel(request, org, circle, thread)
                from core import collective_voice_pages
                collective_voice_pages.on_topic(request, thread, context)
            except discussion.DiscussionUnavailable:
                return render(request, "core/discussion_unavailable.html",
                              {"back_organisation": _back_organisation(request.user, org)}, status=404)
            _closed_vote_ring(context)
            from core import board_seats
            context["asked_by"] = board_seats.asked_without_a_seat(thread)
            # Only a law that a Coordinator without a seat asked for can carry and put nothing in force for its words (0304).
            context["seat_outcome"] = board_seats.outcome(org, thread) or (
                first_laws.not_in_force(thread) if context["asked_by"] else None)
            if board_seats.overtaken_lines(context["seat_outcome"]):
                for post in context["posts"]:
                    if post.get("time_word") == "Took effect" and post.get("result_url"):
                        post["time_word"] = "Decided"
            # Who asked is history and stays. That any trustee may prepare it lasts while its words do (direction 347).
            context["trustees_prepare"] = bool(context["asked_by"]) and board_seats.words_kept(thread)
            if (context["vote"] or {}).get("election"):
                from core import election_pages
                context["election"] = election_pages.nominations_panel(request, org, circle, thread)
            # An asking to confirm what was entered: the documents it listed, each linked (direction 201).
            from core import board_confirmation
            context["confirms"] = board_confirmation.panel(org, thread)
            context["confirms_nothing"] = context["confirms"] and board_confirmation.confirms_nothing(thread)
        try:
            with transaction.atomic():
                context["about"] = topic_subjects.read(request.user, thread, org, circle)
        except DatabaseError as exc:
            # The Topic stands without the line.
            log.warning("What the Topic is about could not be read (%s)", type(exc).__name__)
        if reply_gate(context) is None:
            context["reply_command"] = issue_form(request, "reply", org, circle, thread=thread)
        from core import discussion_edit
        discussion_edit.offer(request, context, org, circle, thread)
        from core import vote_words
        found = vote_words.attached(thread)
        _vote_display_constraints(context, found, thread)
        if (found or {}).get("kind") == "GI":
            context["intention_url"] = reverse("circle_objective_vote", args=[org, circle, thread])
        vote_words.put_on_topic(context, found, request.user, org)
        if found and "vote" in context:  # A voting Policy is always put to the Board with its law attached.
            from core import voting_policy_board
            voting_policy_board.on_topic(request, org, circle, thread, context)
    else:
        group_forum(context["categories"], request.GET)
        context["welcome_open"] = any(c["functional_code"] == "WELCOME" and c["probation_open"] and not c["retired"]
                                      for c in context["categories"])
        if context.get("governance_board"):
            context["news"] = announcements.section(request, org)
        context["forum_reader"] = salted_hmac("forum-display-preferences", str(request.user.pk)).hexdigest()
    return render(request, template, dict(context, library_org=org))


def _discussion_groups(rows):
    members, lately, earlier, empty = [], [], [], []
    for row in rows:
        if row.get("circle_uuid", False) is None:
            members.append(row)
        elif not row["topic_count"]:
            empty.append(row)
        elif row["latest"] >= row["audience_at"] - timedelta(days=30):
            lately.append(row)
        else:
            earlier.append(row)
    return [dict(heading=heading, rows=group) for heading, group in (
        ("", members),
        ("Lately", sorted(lately, key=lambda r: r["latest"], reverse=True)),
        ("Earlier", sorted(earlier, key=lambda r: r["latest"], reverse=True)),
        ("No Topics yet", sorted(empty, key=lambda r: r["label"].casefold())),
    ) if group]


@personal_response
@login_required(login_url="login")
@require_safe
def discussion_index(request, org):
    try:
        with transaction.atomic():
            organisation, rows = discussion_posts.organisation_discussions(credential=request.user, organism_uuid=org)
            if len(rows) == 1 and rows[0]["circle_kind"] == "GOVERNANCE" and not request.GET:
                return redirect("board_discussion", org=org, circle=rows[0]["circle_uuid"])
            from core import vote_words
            vote_words.retitle(rows)
    except (member_navigation.NavigationUnavailable, discussion.DiscussionUnavailable):
        return render(request, "core/organisation_unavailable.html", status=404)
    for row in rows:
        row["url"] = reverse("board_discussion", args=(org, row["circle_uuid"]))
    return render(request, "core/discussion_index.html", dict(organisation=organisation, library_org=org,
                                                               news=announcements.section(request, org), groups=_discussion_groups(rows)))


@personal_response
@login_required(login_url="login")
@require_safe
def board_discussion(request, org, circle):
    """Show a Circle's categories, the Board's included, and the Topics this reader may open; read only."""
    return _page(request, org, circle)


@personal_response
@login_required(login_url="login")
@require_safe
def discussion_topic(request, org, circle, thread):
    """Show one Topic's posts at their recorded versions to a reader who may open it; read only."""
    return _page(request, org, circle, thread)


# INTEVIA's words on a carried decision with no act attached (HG capture Z of 24 Nov 2026, Q4).
NO_ACTION = ("INTEVIA recorded the Board's decision here, separately from any work on it. "
             "INTEVIA does not move money.")
# The outcomes in which the body decided the wording; in any other, the wording was only voted on.
_DECIDED = ("QUALIFIED", "NOT_QUALIFIED_VOTE", "NOT_QUALIFIED_TIE")


def result_time_word(kind, disposition=None):
    """Name the first time row on both the Topic and result page (captures AH and GK)."""
    if kind == "QUALIFIED" and disposition in (None, "APPLIED"):
        return "Took effect"
    if kind in _DECIDED:
        return "Decided"
    return "Result recorded"


def result_time(kind, effective_at, recorded_at, disposition=None):
    """The name and the instant of a result's time, set here once for the Topic and the result page.

    HG capture BW of 25 Nov 2026, BW1: every "Result recorded" label shows the time the result was
    recorded. "Took effect" and "Decided" keep the result's effective time. A record that carries no recorded
    time falls back to its effective time.
    """
    word = result_time_word(kind, disposition)
    if kind in _DECIDED or recorded_at is None:
        return word, effective_at
    return word, recorded_at


def _minute(stamp):
    return stamp.astimezone(timezone.utc).replace(second=0, microsecond=0)


def _result_context(record, seat_late=None):
    """Give the result page its times, its wording heading and INTEVIA's no-action words.

    The act's facts hold the closing time as ISO 8601 text, while its stamps are datetimes, so
    the text is parsed before it is shown or compared. "Result recorded" is given only when its
    minute differs from the closing time's (capture Z, Q2). A result with no ballot had no voting
    to close, so it has neither row.
    """
    closed = record.get("closed_at") if record.get("ballot") is not None else None
    if isinstance(closed, str):
        closed = parse_datetime(closed)
    recorded = record.get("recorded_at")
    differs = closed is not None and recorded is not None and _minute(recorded) != _minute(closed)
    time_word, first_time = result_time(record["count"]["kind"], record["effective_at"], recorded, record.get("disposition"))
    if seat_late and time_word == "Took effect":
        time_word = "Decided"
    decided = record["count"]["kind"] in _DECIDED
    board = ("board_total" in record["count"] and (record.get("rule") or {}).get("total") == "SEATED_AT_CLOSE"
             and record.get("event_kind", "DECISION") == "DECISION")
    return {
        # The first time row (``times.took_effect``) is named by ``time_word``. For a result with no decision
        # it is the "Result recorded" row and carries the recorded time, so there is no second row of that name.
        "time_word": time_word,
        "times": {"took_effect": first_time,
                  "voting_closed": closed, "result_recorded": recorded if differs and decided else None},
        "wording_heading": ("Wording decided" if decided else
                            "Wording voted on" if record.get("ballot") is not None else "Wording at closure"),
        "no_action": NO_ACTION if record.get("carried_no_attached_act") else None,
        # The closed vote's ring (part PB-5), from the result's own tally.
        "trustees": board_result_lines(record["count"], record["rule"]) if board else None,
        "ring": result_ring(record["tally"], "trustees who could vote" if board else RING_ELECTORATE)
                if record.get("tally") else None,
        # Captures AP1 and AQ4: the red card above the Decision card; its Outcome row then reads "No decision".
        # Never for an election, whose Outcome row keeps its own stored sentence (captures AT1 and BW3).
        "danger": (danger_card(record["count"], RING_ELECTORATE)
                   if record["count"]["kind"] == INSUFFICIENT_PARTICIPATION
                   and record.get("event_kind", "DECISION") == "DECISION" else None),
        # Capture AR2: the member's own answer at the foot of the Decision card, as on the Topic.
        "own_answer_card": (own_answer_card(record["own_answer"], voting_open=False)
                            if record.get("own_answer") else None),
        # Capture AT: "How this result was reached", from the result's stored count and its ballot's recorded
        # rule; and the Outcome row's word. Both None for an election or a result with no ballot.
        "tests": (result_tests(record["count"], record.get("rule"), RING_ELECTORATE)
                  if record.get("ballot") is not None and record.get("event_kind", "DECISION") == "DECISION" else None),
        "outcome_word": (outcome_word(record["count"]["kind"])
                         if record.get("ballot") is not None and record.get("event_kind", "DECISION") == "DECISION" else None),
    }


@personal_response
@login_required(login_url="login")
@require_safe
@transaction.atomic
def discussion_result(request, org, circle, thread, result):
    """Open the released result directly, including for an unseated organisation member."""
    scope = dict(credential=request.user, organism_uuid=org, circle_uuid=circle)
    try:
        record = cq_reads.result_post(**scope, thread_uuid=thread, result_uuid=result, governance_only=True,
                                      detail=True)
    except discussion.DiscussionUnavailable:
        return render(request, "core/discussion_unavailable.html",
                      {"back_organisation": _back_organisation(request.user, org)}, status=404)
    from core.independent_pages import settlement_card
    from core.office_journey import office_return
    from core import board_seats
    seat_late = board_seats.overtaken_result(org, thread)
    context = {"result": record, "office_return": office_return(request, org),
               "seat_late": seat_late, **_result_context(record, seat_late)}
    from core import vote_tests
    context["rule_clause"] = vote_tests.clause_words(record, org)
    if context["trustees"] and not record.get("meeting_record"):
        from core import models, whose_rules
        context["whose_rules"] = whose_rules.of_result(models.LivingOrganism.objects.filter(organism_id=org).first(), record)
    if record.get("event_kind") == "ELECTION":
        # An election is never "Carried": its own words say who was elected, or that nobody was.
        from core import election_pages
        context.update(is_election=True, election_result=election_pages.result_page(request, org, circle, thread, result))
    from core import chair_end_vote
    context["chair_ending"] = chair_end_vote.result_note(record.get("chair_ending"))
    context["settlement"] = settlement_card(request, org, circle, thread, result, record.get("settled_policy"))
    try:
        nav = member_navigation.member_navigation(**scope, include_offices=False)
        context.update(organisation=nav["organisation"],
                       circle=next((row for row in nav["circles"] if row["circle_uuid"] == circle), None))
    except member_navigation.NavigationUnavailable:
        pass
    try:
        detail = discussion_posts.read_thread(**scope, thread_uuid=thread)
    except discussion.DiscussionUnavailable:
        detail = None
    else:
        if detail["topic"]["title"] is not None:
            context["topic_url"] = reverse("discussion_topic", args=(org, circle, thread))
            # Capture AW1: the result page names its Topic, only to a reader who may open the Topic.
            context["topic_title"] = detail["topic"]["title"]
    from core import vote_words
    found = vote_words.attached(thread)
    vote_words.put_on_result(record, found, request.user, org)
    context["changed_nothing"] = vote_words.changed_nothing(record, found)
    if context.get("topic_title"):
        context["topic_title"] = vote_words.title(found, context["topic_title"])
    effect = record.get("settled_policy")
    if (effect and effect.get("applied") is True and effect.get("law")
            and effect["kind"] in ("PUBLISH_AND_ADOPT_POLICY", "BUNDLED_BALLOT")):
        from core.law_pages import policy_display_parts

        law = effect["law"]
        try:
            version, _ = library_laws.our_law_version(
                credential=request.user, organism_uuid=org,
                binding=law["binding"], version_number=law["number"])
            if (version["binding"] != law["binding"] or version["version_number"] != law["number"]
                    or version["issuer"] != org):
                raise library_laws.LawReadUnavailable()
        except library_laws.LawReadUnavailable:
            context["settlement"].pop("law_url", None)
            context["settlement"].pop("law", None)
        else:
            context["adopted_policy_parts"] = policy_display_parts(
                request.user, version["issuer"], version["content"], law["title"])
    elif effect and effect.get("applied") is False:
        from core.law_pages import law_display_parts
        from src.intevia.services.library_laws import law_heading
        from src.intevia.services import settled_policy
        try:
            voted = settled_policy.voted_wording(request.user, org, circle, thread, record, detail)
        except discussion.DiscussionUnavailable:
            return render(request, "core/discussion_unavailable.html",
                          {"back_organisation": _back_organisation(request.user, org)}, status=404)
        policy = voted.pop("policy", None)
        if policy is not None:
            voted["policy_title"], body = law_heading(policy)
            voted["parts"] = law_display_parts(request.user, org, body)
        context["voted_instrument"] = voted
    if ((record.get("count") or {}).get("kind") == "NOT_QUALIFIED_TIE"
            and "meeting_present" not in record["count"] and not empty_vote(record["count"])):
        from core.discussion_vote import casting_note
        context["casting_note"] = casting_note(org)
    if context.get("topic_url") and (record.get("count") or {}).get("kind") in ("QUALIFIED", "NOT_QUALIFIED_VOTE", "NOT_QUALIFIED_TIE"):
        from core.policy_suggestions import entry_url
        context["suggest_url"] = entry_url(request.user, org, circle=circle, thread=thread, result=result)
    from core import service_work_pages
    context["work"] = service_work_pages.on_decision(request, org, circle, thread, result, seat_late=seat_late)
    from core import minutes
    context["decided_words"] = minutes.first_words(record)
    from core import collective_voice_pages
    collective_voice_pages.on_result(request, org, circle, thread, result, context)
    from core import voting_policy_board
    voting_policy_board.on_result(request, org, circle, thread, context)
    return render(request, "core/discussion_result.html", dict(context, library_org=org))
