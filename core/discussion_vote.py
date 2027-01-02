"""The Board vote card and its member commands on an admitted Suggestion."""
import logging
from datetime import timezone
from uuid import UUID, uuid5

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import DatabaseError, IntegrityError, InterfaceError, transaction
from django.http import HttpResponseRedirect
from django.urls import reverse
from django.utils.dateparse import parse_datetime
from django.utils.formats import date_format

from core.cache import personal_response
from core import discussion_forms as forms, sealed_referral
from core import meeting_history, publication_vote, vote_result_problem
from src.intevia.services import board_clarity
from src.intevia.services import timed_events_handoff as handoff, vote_result_recovery
from core.law_pages import policy_display_parts
from core.vote_tests import TIE, board_open_words, progress_line, vote_rule_rows
from core.ui import INSUFFICIENT_PARTICIPATION, ballot_choice_labels, count_ring, danger_card, own_answer_card, vote_status_line
from core.ui_views import is_prefetch
from src.intevia.services import committee_refresh, cq, cq_reads, discussion, discussion_posts, library_laws

log = logging.getLogger(__name__)


def _utc(value):
    return date_format(value.astimezone(timezone.utc), "j F Y, H:i") + " UTC"


def _minute(value):
    return value.astimezone(timezone.utc).replace(second=0, microsecond=0)


def _board_decision(vote):
    return vote.get("body_kind") == "BOARD" and (not vote.get("election") or vote.get("board_confirmation", False))


def _vote_card(vote, count=None):
    """Read the stage once for the status line, wording heading and edit note."""
    phase = vote["phase"]
    deadline = vote.get("deadline")
    read_at = vote.get("read_at")
    response = vote.get("response_deadline")
    deadline_passed = deadline is not None and read_at is not None and read_at >= deadline
    draft = "Wording to be decided"
    if phase in ("PREPARATION", "PREPARATION_DUE"):
        if phase == "PREPARATION_DUE" or deadline_passed:
            line = "Preparation deadline passed" + (" · " + _utc(deadline) if deadline else "")
        else:
            line = "Preparation" + (" · Deadline " + _utc(deadline) if deadline else "")
        return line, draft, phase == "PREPARATION"
    if phase == "CLARITY":
        if response and read_at and read_at >= response:
            return "Clarity response period ended", draft, False
        if deadline_passed:
            line = "Clarity period ended" + (" · Respond by " + _utc(response) if response else "")
            return line, draft, False
        line = "Clarity" + (" · Confirm by " + _utc(deadline) if deadline else "")
        return line, draft, deadline is not None and read_at is not None
    if phase == "VOTING":
        if deadline_passed:
            # The ruled render's words (HG capture H, 2b): say when voting closed.
            return "Voting closed · Closed " + _utc(deadline), "Wording voted on", False
        line = "Voting open" + (" · Closes " + _utc(deadline) if deadline else "")
        return line, "Wording being voted on", False
    if phase in ("RESULT", "CLOSED", "WITHDRAWN", "NO_BALLOT"):
        kind = vote.get("outcome")
        if phase == "WITHDRAWN":
            status = "Suggestion withdrawn"
        elif phase == "CLOSED" and kind != "NO_DECISION_BOARD_ACTIVATED":
            status = "Suggestion closed"
        elif phase == "NO_BALLOT" or vote.get("head_operation") == "NO_BALLOT":
            status = "No vote opened"
        elif kind in ("QUALIFIED", "NOT_QUALIFIED_VOTE", "NOT_QUALIFIED_TIE"):
            status = "Decided"
        else:
            status = "Vote ended"
        outcome = None if status == "No vote opened" else cq_reads.result_label(kind, count or {})
        if kind == TIE and _board_decision(vote) and not count:
            # The head alone does not distinguish silence from equal votes.
            outcome = "Not carried."
        if kind == TIE and vote.get("election") and not count:
            # The same for an election: nobody may have voted. Its own panel says which (direction 488).
            outcome = "Nobody is elected."
        outcome = outcome or cq_reads.no_ballot_label(kind, board=_board_decision(vote))
        if kind == "NO_DECISION_CLARITY_THRESHOLD" and vote.get("board_clarity"):
            outcome = "Too few trustees were clear on the final wording."
        if kind == "NO_DECISION_BOARD_ACTIVATED":
            outcome = "The Board became active. No decision was reached."
        if kind == INSUFFICIENT_PARTICIPATION and not vote.get("election"):
            # Capture AQ1: the red card above the vote card says this, so the status line does not repeat it.
            # An election has no red card (capture BW3), so its line keeps its outcome.
            outcome = None
        if outcome and ". " not in outcome:
            outcome = outcome.removesuffix(".")
        date = vote.get("effective_at")
        if vote.get("ballot_uuid") and status in ("Decided", "Vote ended"):
            # HG capture Z of 24 Nov 2026, Q2 (C1-403): a vote was held, so each time is named.
            # The result's stamp is when it was recorded; that is shown only when its minute
            # differs from the close of voting.
            closed = vote.get("closed_at")
            if isinstance(closed, str):
                closed = parse_datetime(closed)
            times = ["Voting closed " + _utc(closed)] if closed else []
            if date and (closed is None or _minute(date) != _minute(closed)):
                times.append("Result recorded " + _utc(date))
            line = " · ".join([part for part in (status, outcome) if part] + times)
        else:
            line = " · ".join(part for part in (status, _utc(date) if date else None, outcome) if part)
        heading = "Wording at closure"
        if vote.get("ballot_uuid"):
            heading = "Wording decided" if status == "Decided" else "Wording voted on"
        return line, heading, False
    line = {
        "CLARITY_GATE": "Clarity confirmations required",
        "RESPONSE_DUE": "Clarity response period ended",
        "VOTES_CAST": "Votes cast",
    }.get(phase, "Vote status unavailable")
    return line, "Wording voted on" if vote.get("ballot_uuid") else "Wording at closure", False


def vote_line(vote, count=None):
    """Return just the status line for callers that do not render the card."""
    return _vote_card(vote, count)[0]


CLARITY_LABELS = {
    "PROCEED": "Proceed to vote",
    "EXTEND": "Extend Clarity",
    "CONFLICT": "Declare a conflict",
    "CLOSE": "Close without a vote",
    "WITHDRAW": "Withdraw Suggestion",
}
CLARITY_PROMPTS = {
    "CLOSE": ("Close without a vote?", "Clarity will end. No ballot will open on this Suggestion."),
    "WITHDRAW": ("Withdraw this Suggestion?", "Your Suggestion will be recorded as withdrawn. No ballot will open."),
}


def _clarity_forms(vote, request, org, circle, thread):
    """Build the admitted choices and sign the selected conflict or stop form."""
    topic = reverse("discussion_topic", args=(org, circle, thread))
    selected = request.GET.get("clarity")
    controls = []
    admitted = vote.get("clarity_actions", ())
    for operation, label in CLARITY_LABELS.items():
        if operation not in admitted or (vote.get("clarity_url") and operation in board_clarity.STEPS):
            continue
        slug = operation.lower()
        control = {"operation": operation, "label": label,
                   "url": reverse("discussion_clarity_" + slug, args=(org, circle, thread))}
        needs_prompt = operation in CLARITY_PROMPTS
        if needs_prompt or operation == "CONFLICT":
            anchor = "#clarity-confirmation" if needs_prompt else "#clarity-input"
            control["preview_url"] = topic + "?clarity=" + slug + anchor
        else:
            control["variant"] = "secondary" if operation == "EXTEND" else "primary"
        if "preview_url" not in control or selected == slug:
            control["token"] = forms.issue_form(
                request, operation, org, circle, thread=thread, window=vote["clarity_window"],
                version=vote["clarity_version"], confirmation=operation if needs_prompt else None,
            )
        if needs_prompt and selected == slug:
            heading, effect = CLARITY_PROMPTS[operation]
            vote["clarity_prompt"] = {**control, "heading": heading, "effect": effect, "cancel": topic + "#vote"}
        elif operation == "CONFLICT" and selected == slug:
            vote["member_form"] = {**control, "field": "basis", "field_label": "Reason for your conflict of interest",
                                   "submit": "Declare conflict", "cancel": topic + "#vote"}
        else:
            controls.append(control)
    vote["clarity_controls"] = controls


# INTEVIA's line for a member who reads an open vote they cannot answer. A declared
# conflict already has its own line in the same box.
BALLOT_NOTES = {
    code: forms.VOTE_REASONS[code] for code in ("CQ_SAT_OUT", "CQ_PROBATION_VOTE")
}


def _live_numbers(vote, ballot):
    """Share the same public arithmetic without changing who is offered an answer."""
    vote["status_line"] = vote_status_line(ballot["answered"], ballot["eligible"])
    total = ballot.get("board_total")
    label = "trustees who can vote" if total is not None else vote["electorate_label"]
    vote["ring"] = count_ring(ballot["answered"], ballot["eligible"], label)
    rows = vote_rule_rows(ballot["eligible"], ballot.get("required"), ballot.get("rule"),
                          vote["electorate_label"], board_total=total)
    if total is not None:
        vote.update(board_open_words(ballot))
    elif rows:
        vote["progress"] = progress_line(ballot["answered"], ballot["required"])
    if rows:
        vote["rule_rows"] = rows


def _ballot_state(vote, request, org, circle, thread):
    """Add the count-only status, then one of: the member's own answer, the ballot form or its button.

    The form is signed for the one ballot the page read, so an answer can never
    move to a later attempt. A member who cannot answer receives no button.
    """
    ballot = vote["ballot"]
    live = vote["read_at"] < vote["deadline"]
    if live:
        _live_numbers(vote, ballot)
    labels = ballot_choice_labels()
    if ballot.get("own_answer"):
        vote["own_answer_label"] = labels[ballot["own_answer"]]
        # The card's wording follows the deadline, also while the result is still due (capture BK2; Astra's P2-2).
        vote["own_answer_card"] = own_answer_card(ballot["own_answer"], voting_open=live)
    elif live and ballot.get("may_answer"):
        topic = reverse("discussion_topic", args=(org, circle, thread))
        try:
            sealed_referral.check_opening(request, org, circle, thread, ballot["ballot_uuid"])
        except discussion.DiscussionUnavailable:
            vote["needs_opening"] = True
            return
        if request.GET.get("ballot") == "answer":
            vote["ballot_form"] = {
                "url": reverse("discussion_answer", args=(org, circle, thread)),
                "token": forms.issue_form(request, "ANSWER", org, circle, thread=thread, ballot=ballot["ballot_uuid"]),
                "options": [(option, labels[option]) for option in ballot["options"]],
                "cancel": topic + "#vote",
            }
        else:
            vote["answer_url"] = topic + "?ballot=answer#ballot-form"
    elif live:
        vote["ballot_note"] = BALLOT_NOTES.get(ballot.get("answer_refusal"))
    if ballot.get("recovery") == "PAUSED":
        vote["ballot_note"] = "Voting is paused while the organisation restores its Coordinator. Your recorded answers are kept."
    elif ballot.get("recovery") == "ENDED":
        vote["ballot_note"] = "The organisation has closed. The recorded answers are kept."
    elif ballot.get("resumed"):
        vote["ballot_note"] = "The Coordinator has been restored. The recorded answers are ready to count."

# Interim C1-279. Retire each manual route only when C1-228 covers its rule act.
DUE_RECORDED = "The result of this vote is on record."
DUE_NOTHING = "Nothing is due on this Suggestion now."
DUE_PENDING = "This decision is still due. Try the check again. If it stays due, contact an Organisation Coordinator."
DUE_CHANGED = "This Suggestion has moved on. Check its current stage on the Topic."


@transaction.atomic
def _admitted_due(user, org, circle, thread):
    _, page = forms._read_page(user, org, circle, thread)
    independent = page.get("independent")
    visible = bool(independent["phase"]) if independent else not page.get("division")
    if (page["topic"]["topic_type"] != "SUGGESTION" or not page["posts"]
            or page["posts"][0]["hidden"] or not visible or (page.get("instrument") or {}).get("reason")):
        raise discussion.DiscussionUnavailable()
    vote = cq.board_topic_vote(credential=user, organism_uuid=org, circle_uuid=circle,
                               thread_uuid=thread, include_due=True)
    if not vote or not vote.get("due_head"):
        raise discussion.DiscussionUnavailable()
    return page, vote


def _due_line(vote, request, page):
    if vote["phase"] == "RESULT":
        return DUE_RECORDED
    if vote.get("due_blocked"):
        return "This decision cannot move on while the organisation is in recovery or closed."
    if vote.get("due_action"):
        if forms._occupied(request.user, page["board_org"], page["board_circle"], chair=True):
            return "This decision is still due. Try the check again. If it stays due, contact the Board Chair."
        return DUE_PENDING
    if vote["phase"] in ("CLOSED", "WITHDRAWN", "NO_BALLOT"):
        return "This Suggestion has ended. Check the record on the Topic."
    return DUE_CHANGED


def _record_due(request, org, circle, thread, context, signed_head):
    """Record what is due, only for a reader of this Topic and only from a submitted form.

    The rule's own catch-up decides what is due and commits each journey itself,
    so it runs outside this view's transaction. Reading a page never calls it.
    """
    page, before = _admitted_due(request.user, org, circle, thread)
    context.update(page)
    success = False
    if not before.get("due_action") or before["due_head"] != signed_head:
        if before["phase"] == "RESULT":
            line = "The result is already on record. Nothing more is due on this vote."
        elif before.get("due_blocked"):
            line = _due_line(before, request, page)
        else:
            line = DUE_CHANGED if before.get("due_action") else DUE_NOTHING
    else:
        failure = None
        try:
            context["due_sweep_started"] = True
            cq.catch_up(credential=request.user)
        except discussion.DiscussionRefused as exc:
            if exc.code == "DISC_UNAVAILABLE":
                raise discussion.DiscussionUnavailable() from None
            # Capture O: the sweep records each piece of due work in its own transaction, so a refusal
            # from here on may follow work already recorded. The receipt must not say nothing was recorded.
            failure = exc.code if exc.code == committee_refresh.CODE else "due_refused"
        except (DatabaseError, InterfaceError):
            # Capture Q (D2): an unknown outcome after the sweep began takes capture O's form, with the unknown reason.
            failure = "unknown"
        try:
            fresh, after = _admitted_due(request.user, org, circle, thread)
        except discussion.DiscussionRefused as exc:
            if exc.code == "DISC_UNAVAILABLE":
                raise discussion.DiscussionUnavailable() from None
            return forms.refusal(request, "unknown", context, swept=True)
        except (DatabaseError, InterfaceError):
            return forms.refusal(request, "unknown", context, swept=True)
        line = _due_line(after, request, fresh)
        if failure:
            fresh["due_status"] = line
            fresh["due_contact"] = bool(after.get("due_action") and not after.get("due_blocked") and after["phase"] != "RESULT")
            return forms.refusal(request, failure, fresh, swept=True)
        success = (before["due_head"] != after["due_head"] and not after.get("due_action")
                   and not after.get("due_blocked"))
        if before["due_head"] == after["due_head"] and not after.get("due_action") and not after.get("due_blocked"):
            line = DUE_NOTHING
    messages.info(request, line)
    response = HttpResponseRedirect(reverse("discussion_topic", args=(org, circle, thread)) + "#vote")
    response.status_code = 303
    if success:
        handoff.confirm()
    return response


def casting_note(org):
    """The sentence about a casting vote for a page that shows equal votes (voting_rules.casting_note), or "" where
    there is none. If it cannot be read, that is logged and "" is given, so the page is shown all the same."""
    from core import voting_rules
    try:
        with transaction.atomic():
            return voting_rules.casting_note(org)
    except Exception as error:
        log.warning("The constitution's casting vote could not be read. %s", type(error).__name__)
        return ""


def panel(request, org, circle, thread):
    """Return the admitted Suggestion reader's panel and any permitted command.

    A withheld read or a database failure supplies no panel. A known command
    refusal may still leave the reader the wording and vote line.
    """
    try:
        history = meeting_history.read(credential=request.user, organism_uuid=org, circle_uuid=circle,
                                       thread_uuid=thread)
        if history and not history["returned"]:
            return dict(phase=history["phase"], meeting_record=history, body_kind="BOARD")
        vote = cq.board_topic_vote(credential=request.user, organism_uuid=org,
                                   circle_uuid=circle, thread_uuid=thread,
                                   preview_prepared=request.GET.get("prepare") == "1", include_publications=True, include_due=True)
        if vote and vote.get("election") and "NO_DECISION_FEWER_THAN_THREE" in (
                vote.get("outcome"), (vote.get("confirmation") or {}).get("destination")):
            vote["board_confirmation"] = cq_reads.board_decision(thread)
        if vote and vote.get("held_words"):
            vote["held_clauses"] = policy_display_parts(request.user, org, vote.pop("held_words"))
        if vote and vote.get("policy_kind"):
            named = (vote["policy_reference"], int(vote["policy_version"]))
            vote["policy_title"] = library_laws.recorded_titles([named]).get(named, "")
            vote["instrument_parts"] = policy_display_parts(request.user, org, vote.pop("instrument_text"))
    except DatabaseError:
        return None
    if vote and vote.get("phase"):
        if board_clarity.has_page(vote, thread):
            vote["clarity_url"] = reverse("discussion_clarity", args=(org, circle, thread))
        vote["line"], vote["wording_heading"], vote["editable_wording"] = _vote_card(vote)
        if vote.get("election"):
            # An election's preparation is its nominations. The stage and its times are unchanged.
            vote["line"] = vote["line"].replace("Preparation deadline passed", "Nominations closed").replace(
                "Preparation · Deadline", "Nominations · Close")
            # Direction 375: an election's words are its record's, so none are to be written or changed.
            vote["editable_wording"] = False
            if vote["wording_heading"] == "Wording to be decided":
                vote["wording_heading"] = "What this election decides"
        if vote.get("outcome") == INSUFFICIENT_PARTICIPATION and not vote.get("election"):
            # The page adds the counts from the result post once it has read it (discussion_pages._closed_vote_ring).
            # An election never takes the red card (HG capture BW of 25 Nov 2026, BW3).
            vote["danger"] = danger_card()
        body_kind = vote.get("body_kind", "BOARD")
        members, office = {
            "BOARD": ("Board members", "Board Chair"),
            "CIRCLE": ("Circle members", "Circle Coordinator"),
            "COMMITTEE": ("committee members", "Circle Coordinator"),
        }[body_kind]
        vote["electorate_label"] = "voters" if vote.get("election") else members
        vote["office_label"] = office
        if body_kind == "BOARD":
            # Who does the Chair's part while there is no Chair, in the words every page of the Board uses.
            from core import election_pages
            vote["chairs_part"] = election_pages.chairs_part(request.user, org, circle)
        if vote.get("clarity_actions"):
            _clarity_forms(vote, request, org, circle, thread)
        if vote.get("confirmation_counts") and vote["read_at"] < vote["deadline"]:
            _live_numbers(vote, vote["confirmation_counts"])
        if vote.get("ballot"):
            _ballot_state(vote, request, org, circle, thread)
        elif vote.get("decided_own_answer"):
            # Capture N: after the result, the member's own answer stays on their page.
            vote["own_answer_label"] = ballot_choice_labels()[vote["decided_own_answer"]]
            vote["own_answer_card"] = own_answer_card(vote["decided_own_answer"], voting_open=False)
        if vote.get("due_action") or vote.get("result_due"):
            vote["due_url"] = reverse("discussion_record_result", args=(org, circle, thread))
            vote["due_command"] = forms.issue_form(
                request, "RECORD_DUE", org, circle, thread=thread, window=vote.get("due_head"))
            vote["due_label"] = ("Record the result" if vote.get("result_due")
                                 else "Check for due decisions")
        if vote.get("confirm_version") is not None:
            vote["confirm_command"] = forms.issue_form(
                request, "CONFIRM", org, circle, thread=thread, version=vote["confirm_version"])
        if vote.get("question_version") is not None:
            topic = reverse("discussion_topic", args=(org, circle, thread))
            vote["question_url"] = topic + "?clarity=question#clarity-input"
            if request.GET.get("clarity") == "question":
                vote["member_form"] = {
                    "operation": "QUESTION", "field": "markdown", "field_label": "Your question",
                    "submit": "Submit question", "cancel": topic + "#vote",
                    "url": reverse("discussion_clarity_question", args=(org, circle, thread)),
                    "token": forms.issue_form(request, "QUESTION", org, circle, thread=thread,
                                              version=vote["question_version"]),
                }
    if vote and vote.get("outside_answer"):
        from core import outside_meeting
        answer = outside_meeting.describe(**vote.pop("outside_answer"))
        if history and history["returned"] and answer["answer"] == "NO":
            answer["lines"] = ("The trustees can decide only at a meeting.", "You can still discuss the Suggestion here.")
        if answer["answer"] == "NO" or vote.get("operation") == "INITIATE":
            vote.update(outside=answer, outside_url=outside_meeting.link(org))
    if vote and vote.get("operation"):
        op = vote["operation"]
        if op == "INITIATE":
            vote["command"] = forms.issue_form(request, op, org, circle, thread=thread,
                                               version=vote["opening_version"])
            typed = vote.get("typed_mandate")
            if typed:
                vote.pop("publications", None)
                vote.pop("adoptions", None)
                vote["command"] = forms.issue_form(request, op, org, circle, thread=thread,
                    version=vote["opening_version"], confirmation={"typed_mandate": typed})
            else:
                if history and history["returned"]:
                    vote.pop("publications", None)
                    vote.pop("adoptions", None)
                else:
                    publication_vote.sign_choices(request, vote, org, circle, thread)
            vote.update(route="discussion_put_forward", label="Put to a Board vote")
        else:
            topic = reverse("discussion_topic", args=(org, circle, thread))
            vote["prepare_url"] = topic + "?prepare=1#prepare"
            if "confirmation" in vote:
                preview = vote["confirmation"]
                vote["cancel_url"] = topic + "#vote"
                vote["command"] = forms.issue_form(request, op, org, circle, thread=thread, confirmation=preview)
                vote["no_vote_reason"] = cq_reads.no_ballot_label(
                    preview["destination"], board=_board_decision(vote)) or "The reason is unavailable."
    return vote


@personal_response
@login_required(login_url="login")
def submit(request, org, circle, thread, operation):
    """Submit a signed Board command for its authorised reader and redirect to the Topic.

    The writer checks standing under lock. Invalid requests receive the five-part
    refusal or the private unavailable page when the Topic cannot be disclosed.
    """
    if request.method != "POST":
        return forms.refusal(request, "method")
    if is_prefetch(request) or any("prerender" in request.headers.get(key, "").lower()
                                   for key in ("Purpose", "Sec-Purpose")):
        return forms.refusal(request, "preview")
    context = {}
    doubtful = None

    chair_page = False

    def changed():
        from core import board_clarity as clarity_page
        return clarity_page.show(request, org, circle, thread, changed=True)

    def private_refusal():
        if context.get("due_sweep_started"):
            return forms._unavailable(request, org, outcome_uncertain=True)
        return forms._unavailable(request, org, refused_submission=True)

    try:
        data = forms._envelope(request, forms._one(request.POST, "vote_command"),
                               operation, org, circle, thread)
        if operation == "PREPARED" and not data.get("confirmation"):
            raise discussion.DiscussionRefused(code="form")
        if operation == "ANSWER" and not data.get("ballot"):
            raise discussion.DiscussionRefused(code="form")
        if operation in CLARITY_LABELS:
            if not data.get("window") or not data.get("version"):
                raise discussion.DiscussionRefused(code="form")
            if operation in CLARITY_PROMPTS and data.get("confirmation") != operation:
                raise discussion.DiscussionRefused(code="form")
        chair_page = operation in board_clarity.STEPS and "clarity_stamp" in data
        if operation == "RECORD_DUE":
            return _record_due(request, org, circle, thread, context, data.get("window"))
        if operation == "INITIATE" and "confirmation" in data:
            if not isinstance(data["confirmation"], dict):
                raise discussion.DiscussionRefused(code="form")
            context["policy_vote_intent"] = data["confirmation"].get("intent")
        key = UUID(data["request"])
        if operation == "ANSWER":
            # "This decision is critical" is kept first, in its own transaction, apart from the answer (direction 592).
            from core import collective_voice_pages
            sealed_referral.check_opening(request, org, circle, thread, UUID(data["ballot"]))
            collective_voice_pages.before_answer(request, UUID(data["ballot"]))
        with cq.command_atomic():
            # Take the writer's identity, request and organisation locks in its order.
            actor = discussion._actor(request.user)
            cq._lock(key, org)
            _, released = forms._read_page(request.user, org, circle, thread)
            context.update(released)
            if context["topic"]["topic_type"] != "SUGGESTION" or context["posts"][0]["hidden"]:
                raise discussion.DiscussionUnavailable()
            args = dict(credential=request.user, organism_uuid=org, circle_uuid=circle,
                        thread_uuid=thread, request_uuid=key)
            if operation == "INITIATE":
                typed = data.get("confirmation", {}).get("typed_mandate")
                if typed:
                    cq.put_forward(**args, version_uuid=UUID(data["version"]), attachment=typed)
                elif "policy_vote_intent" in context:
                    reviewed = publication_vote.submit(request, context, args, actor, data)
                    if reviewed is not None:
                        return reviewed
                else:
                    cq.put_forward(**args, version_uuid=UUID(data["version"]))
            elif operation == "CONFIRM":
                cq.confirm_clarity(**args, version_uuid=UUID(data["version"]))
            elif operation == "QUESTION":
                denied = forms.reply_gate(context)
                if denied:
                    raise discussion.DiscussionRefused(code=denied)
                markdown = forms._one(request.POST, "markdown")
                if not markdown.strip():
                    raise discussion.DiscussionRefused(code="question_text")
                cq.raise_clarity_question(**args, version_uuid=UUID(data["version"]))
                discussion_posts.reply(
                    **(args | {"request_uuid": uuid5(key, "clarity-question-reply")}),
                    post_uuid=UUID(data["post"]), markdown=markdown,
                    category_uuid=context["category"]["category_uuid"],
                )
            elif operation == "ANSWER":
                choice = forms._one(request.POST, "choice", "")
                if choice not in cq.BALLOT_OPTIONS:
                    raise discussion.DiscussionRefused(code="CQ_CHOICE")
                signed = UUID(data["ballot"])
                # Capture N: under the submission lock, a form for a ballot the Topic has since
                # replaced is refused, even when it would replay its own earlier receipt.
                current = cq.board_topic_vote(credential=request.user, organism_uuid=org,
                                              circle_uuid=circle, thread_uuid=thread, answer_check=True)
                if current is None:
                    raise discussion.DiscussionUnavailable()
                if current.get("ballot_uuid") != signed:
                    raise discussion.DiscussionRefused(code="CQ_VOTE_CLOSED")
                # The ballot the form was signed for, never the Topic's latest one.
                if current.get("typed_kind") in vote_result_recovery.KINDS:
                    doubtful = {"ballot": signed, "key": key, "operation": "ANSWER"}
                sealed_referral.check_opening(request, org, circle, thread, signed, answering=True)
                cq.answer(**args, ballot_uuid=signed, choice=choice)
            elif operation in CLARITY_LABELS:
                if operation in board_clarity.STEPS:
                    if chair_page:
                        current, record = board_clarity.read(request.user, org, circle, thread, context["posts"])
                        if (operation not in current.get("clarity_actions", ())
                                or record.get("stamp") != data["clarity_stamp"]):
                            raise discussion.DiscussionRefused(code="clarity_changed")
                    else:
                        # Old Topic forms stay valid only on the old journey.
                        current = cq.board_topic_vote(credential=request.user, organism_uuid=org,
                                                      circle_uuid=circle, thread_uuid=thread)
                        if board_clarity.has_page(current, thread):
                            raise discussion.DiscussionRefused(code="clarity_changed")
                cq.check_clarity_action(**args, operation=operation, window=UUID(data["window"]),
                                        version=UUID(data["version"]))
                if operation == "CONFLICT":
                    basis = forms._one(request.POST, "basis", "")
                    if not basis.strip():
                        raise discussion.DiscussionRefused(code="conflict_basis")
                    cq.declare_conflict(**args, basis=basis)
                elif operation == "PROCEED":
                    cq.finish_clarity(**args)
                elif operation == "EXTEND":
                    cq.extend_clarity(**args)
                elif operation == "CLOSE":
                    cq.close_without_vote(**args)
                else:
                    cq.withdraw(**args)
            else:
                cq.confirm_prepared(**args, confirmation=data["confirmation"])
    except discussion.DiscussionUnavailable:
        return private_refusal()
    except discussion.DiscussionRefused as exc:
        if exc.code == "DISC_UNAVAILABLE":
            return private_refusal()
        if chair_page:
            return changed()
        code = exc.code
        if operation == "PREPARED" and code == "CQ_PREPARATION" and cq.was_prepared(org, thread):
            code = "already_prepared"
        return forms.refusal(request, code, context)
    except IntegrityError as error:
        try:
            cq.translate_refusal(error)
        except discussion.DiscussionUnavailable:
            return private_refusal()
        except discussion.DiscussionRefused as exc:
            if exc.code == "DISC_UNAVAILABLE":
                return private_refusal()
            if chair_page:
                return changed()
            return forms.refusal(request, exc.code, context)
        except IntegrityError:
            if doubtful:
                return vote_result_problem.response(request, org, circle, thread, **doubtful, error=error)
            return forms.refusal(request, "unknown", context)
    except (DatabaseError, InterfaceError) as error:
        if doubtful:
            return vote_result_problem.response(request, org, circle, thread, **doubtful, error=error)
        return forms.refusal(request, "unknown", context)
    if context.get("policy_vote_intent") == "adopt":
        messages.success(request, f"Adoption of version {data['confirmation']['number']} was put to a Board vote.")
    elif context.get("policy_vote_intent") == "publish":
        messages.success(request, f"Publication of version {data['confirmation']['number']} was put to a Board vote.")
    destination = (reverse("discussion_clarity", args=(org, circle, thread)) if chair_page
                   else reverse("discussion_topic", args=(org, circle, thread)) + "#vote")
    response = HttpResponseRedirect(destination)
    response.status_code = 303
    if operation in ("PREPARED", "ANSWER", "CONFIRM", "QUESTION") or operation in CLARITY_LABELS:
        handoff.confirm()
    if operation in ("QUESTION", "CONFLICT"):
        response._draft_saved = True
    return response
