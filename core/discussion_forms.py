"""Browser forms for the START and REPLY commands of a Circle's discussion, the Board's included."""
import logging

from core import discussion_editor
from uuid import UUID, uuid4, uuid5

from django.contrib.auth.decorators import login_required
from django.core import signing
from django.db import DatabaseError, IntegrityError, InterfaceError
from django.db.transaction import atomic
from django.http import Http404, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.utils.crypto import salted_hmac
from django.views.decorators.http import require_POST, require_safe

from core.cache import personal_response
from core.discussion_pages import _back_organisation, _read_page, discussion_words
from core.ui import TOPIC_TYPES
from core.ui_views import is_prefetch
from src.intevia.services import committee_refresh, discussion, discussion_posts, member_navigation, topic_subjects

log = logging.getLogger(__name__)


FORM_SALT = "core.board-discussion.form.v1"
def help_line(context):
    """Name the nearest coordinator (capture AM): the Circle's short label when the refusal knows the Circle, else the organisation's."""
    label = ((context.get("circle") or {}).get("short_label") or "").strip()
    if not label:
        return "If you need help, contact an Organisation Coordinator."
    return f"If you need help, contact a Circle Coordinator for {label}."


def _occupied(user, org, circle, *, chair):
    if getattr(user, "pk", None) is None or org is None:
        return False
    try:
        with atomic():
            actor, owner, cut, state = member_navigation._admitted_scope(user, org)
            rows = discussion._rows("""
                SELECT c.id, c.circle_uuid
                FROM public.core_circle c
                WHERE c.id = public.cq3_board(%s, %s, %s)
            """, [owner, cut, cut])
            if len(rows) != 1 or (circle is not None and rows[0]["circle_uuid"] != circle):
                return False
            board = rows[0]["id"]
            if state == "PROBATIONARY" and board not in member_navigation._probation_destinations(owner, actor.pk, cut):
                return False
            if chair:
                return discussion._rows(
                    "SELECT count(*)=1 AND bool_and(can_act) AS present FROM public.board_chairs(%s, %s, %s)",
                    [owner, board, cut])[0]["present"]
            return discussion._rows(
                "SELECT EXISTS (SELECT 1 FROM public.circle_holders(%s, %s, %s)) AS present",
                [board, cut, cut])[0]["present"]
    except (member_navigation.NavigationUnavailable, DatabaseError, InterfaceError):
        return False


def reader_help(request, subject, context=None):
    if context is None:
        match = getattr(request, "resolver_match", None)
        scope = match.kwargs if match else {}
        org, circle = scope.get("org"), scope.get("circle")
    else:
        org, circle = context.get("board_org"), context.get("board_circle")
    if subject == "access":
        row = (context or {}).get("circle") or {}
        if circle and row.get("circle_uuid") == circle and _occupied(request.user, org, circle, chair=False):
            return help_line(context)
    elif subject in ("Policy", "decision") and _occupied(request.user, org, circle, chair=True):
        return f"If you have a question about this {subject}, contact the Board Chair."
    return help_line({})


_PARTICIPATION = {
    "CQ_RESTRICTED", "CQ_PROBATION", "CQ_PROBATION_VOTE", "CQ_ELECTORATE", "CQ_CONFIRM_ELIGIBLE",
    "CQ_SAT_OUT", "CQ_CONFLICTED", "CQ_INITIATOR", "CQ_PREPARE_OFFICE", "CQ_PREPARE_SUGGESTION",
    "CQ_CLARITY_OFFICE", "CQ_FINISH_OFFICE", "CQ_WITHDRAW_AUTHOR", "DISC_POST_AUTHORITY",
    "publication_authority", "CQ_FULL_AUDIENCE",
}


def _next_read(context, check):
    org, circle = context.get("board_org"), context.get("board_circle")
    thread = (context.get("topic") or {}).get("thread_uuid")
    if org and (circle or context.get("members_discussion")):
        if thread:
            return reverse("discussion_topic", args=(org, circle, thread)), "Check the Topic" if check else "Back to Topic"
        name = context.get("discussion_name") or "Board discussion"
        return reverse("board_discussion", args=(org, circle)), ("Check the " if check else "Back to ") + name
    return reverse("f0-organisation"), "Your organisations in INTEVIA"


REASONS = {
    "clarity_changed": (409, "The Clarity window or the wording has changed since you opened this form."),
    "conflict_basis": (400, "Give the reason for your conflict of interest in your own words."),
    "question_text": (400, "Enter the text of your question."),
    "form": (400, "The form no longer matches this session or discussion."),
    "csrf": (403, "The form's security check did not pass."),
    "method": (405, "This address accepts a submitted form only."),
    "preview": (400, "A preview cannot submit a discussion form."),
    "DISC_SUGGESTION_FORMAT": (400, "Suggestions use plain text. Check your words before submitting again."),
    "DISC_POST_INPUT": (400, "Enter a title of 1 to 90 characters for a new Topic, choose its type and enter your text."),
    "preparation_changed": (409, "The wording or the next step has changed since you opened the confirmation."),
    "office_type": (400, "Only the Topic type can be linked to an office."),
    "DISC_POST_AUTHORITY": (403, "Your current role does not allow this contribution."),
    "DISC_CATEGORY_RETIRED": (403, "This category has been retired and is open for reading."),
    "DISC_CLOSED": (409, "This Topic is closed to replies."),
    "DISC_HIDDEN": (403, "A hidden Topic cannot receive replies."),
    "DISC_OFFICE_SELECTION": (409, "The selected office definition is no longer a current Board office."),
    "DISC_QUOTE": (400, "Choose a readable earlier post version from this Topic."),
    "DISC_REQUEST_CONFLICT": (409, "This form already recorded a different contribution."),
}


# The edit page's refusals (the posts box, part PB-4): why, then what the author can do next.
EDIT_REASONS = {
    # INTERIM (capture AM2 of 24 Nov 2026): refused by the edit route; a database guard replaces it in the December plan.
    "edit_window": (409, "The 15 minutes for editing this post have ended."),
    "edit_wording_ended": (409, "The time for changing this wording has ended."),
    # Correction PC1-07 (HG capture BX of 25 Nov 2026, BX1): the vote read gave the edit page no panel.
    "edit_wording_unread": (409, "The state of this Suggestion's vote could not be read just now, so its wording cannot be edited."),
    "DISC_POST_INPUT": (400, "Enter the text of your post."),
    "DISC_POST_AUTHORITY": (403, "Only a post's author can edit it, while their membership allows contributions."),
    "DISC_POST_PREDECESSOR": (409, "This post has changed since you opened the edit page."),
    "DISC_HIDDEN": (403, "A hidden post cannot be edited."),
    "DISC_REQUEST_CONFLICT": (409, "This form already saved a different version."),
    "CQ_VOTE_LOCKED": (409, "This wording is locked because voting has opened."),
    "CQ_LOCKED": (409, "This wording is locked because the Board reached clarity on it."),
    "REVIEW_VOTE_WORDS": (409, "INTEVIA wrote these words from the Board's review of its constitution, and the Board "
                               "votes on exactly these words. They cannot be edited."),
    "LAW_VOTE_WORDS": (409, "If this vote carries, the attached Bylaw or Policy comes into force. "
                            "So the words of this vote can't be changed."),
    "VOTE_WORDS": (409, "This vote is decided by its own record, whatever its words say. So its words cannot be edited."),
    "BOARD_SEAT_WORDS": (409, "INTEVIA wrote these words from the seat, the person and the dates, so that the vote "
                              "changes exactly that seat. They cannot be edited."),
    "CQ_WINDOW_LOCKED": (409, "The Clarity period has ended, so this wording can no longer change."),
    "CQ_EDIT_DUE": (409, "The time for responding to Clarity has ended, so this wording can no longer change."),
    "CQ_CLOSED_LOCKED": (409, "This Suggestion closed without a vote, so its wording can no longer change."),
}
EDIT_ACTIONS = {
    "edit_window": "Go back to the Topic. You can post a reply to add to what you wrote.",
    "DISC_POST_INPUT": "Go back to the Topic, open the edit page again and enter your text.",
    "DISC_POST_PREDECESSOR": "Go back to the Topic to read the current version, then open the edit page again.",
    "DISC_REQUEST_CONFLICT": "Go back to the Topic to read the saved version, then open the edit page again.",
    "CQ_VOTE_LOCKED": "To change the wording, start a new Suggestion.",
    "CQ_LOCKED": "To change the wording, start a new Suggestion.",
    "LAW_VOTE_WORDS": "To ask the Board something different, start a new Suggestion.",
    "BOARD_SEAT_WORDS": "To ask the Board something different, start a new vote from the Board's page.",
    "VOTE_WORDS": "To ask something different, start a new vote.",
    "REVIEW_VOTE_WORDS": "To ask the Board something different, reopen an article in the review and send it again.",
    "CQ_WINDOW_LOCKED": "To change the wording, start a new Suggestion.",
    "CQ_EDIT_DUE": "To change the wording, start a new Suggestion.",
    "CQ_CLOSED_LOCKED": "To change the wording, start a new Suggestion.",
    "edit_wording_ended": "To change the wording, start a new Suggestion.",
    "edit_wording_unread": "Go back to the Topic and try again in a moment.",
}


VOTE_REASONS = {
    "due_refused": "A rule prevented the check from completing.",
    committee_refresh.CODE: committee_refresh.REASON,
    "DISC_CLOSED": "This Topic is closed.",
    "CQ_MEETING_ONLY": "The trustees can decide only at a meeting.",
    "CQ_FIRST_BUSINESS": "Other motions wait until your Board's first vote, which confirms its constitution and its rules, has ended.",
    "CQ_DISABLED": "Voting is switched off for this organisation.",
    "CQ_RESTRICTED": "Your membership permits reading only.",
    "CQ_PROBATION": "A probationary member cannot take this vote action.",
    "CQ_INITIATOR": "Only the author or a Coordinator permitted by this organisation can put this Suggestion forward.",
    "CQ_EXISTS": "This Suggestion has already been put to a vote.",
    "CQ_PREPARATION": "The vote is no longer within its preparation period.",
    "already_prepared": "This vote has already been marked as prepared.",
    "CQ_PREPARE_SUGGESTION": "Only the author can mark this Suggestion as prepared.",
    "CQ_PREPARE_OFFICE": "Only the officer or administrator authorised for this vote can mark it as prepared.",
    "CQ_VERSION": "The wording has changed since you opened this form.",
    "CQ_CLARITY_OFFICE": "Only the current Board Chair can take this action.",
    "CQ_FINISH_OFFICE": "Only the current Board Chair can open this vote.",
    "CQ_WITHDRAW_AUTHOR": "Only the author can withdraw this Suggestion.",
    "CQ_WITHDRAW_PHASE": "This Suggestion can no longer be withdrawn.",
    "CQ_CONFLICT_BASIS": "Give the reason for your conflict of interest in your own words.",
    "CQ_CONFLICT_REPEAT": "You have already stepped out of this decision.",
    "CQ_AUTHOR_CLEAR": "You are already clear as the author. You can edit the wording or reply to the discussion.",
    "CQ_CONFLICT_PERIOD": "This stage no longer accepts a conflict declaration.",
    "CQ_CLARITY_PERIOD": "This Suggestion is no longer in Clarity.",
    "CQ_ELECTORATE": "You are outside the eligible membership for this decision.",
    "CQ_WINDOW": "The Clarity period is still open and the conditions for this action have not been met.",
    "CQ_RESPONSE_DUE": "The time for responding to Clarity has ended.",
    "CQ_OPEN_QUESTION": "An open question holds the vote until an extension of Clarity has ended.",
    "CQ_CDPT": "Too few eligible members have confirmed this wording.",
    "CQ_THREE": "At least three eligible members are needed to open the vote.",
    "CQ_LAW": "A provision on which this vote relies is no longer in force.",
    "CQ_CONFIRM_PERIOD": "This vote is no longer accepting Clarity responses.",
    "CQ_CONFIRM_ELIGIBLE": "You are not eligible to respond to this wording.",
    "CQ_RESPONSE_REPEAT": "You already said you were clear on this wording.",
    "CQ_QUESTION_REPEAT": "You already recorded a question about this wording.",
    "CQ_INIT_VERSION": "The opening post has changed since you opened this form.",
    "CQ_FULL_AUDIENCE": "The Suggestion must be visible to everyone eligible for this Board vote.",
    "CQ_SUGGESTION": "Only a Suggestion can be put to a Board vote.",
    "CQ_REQUEST": "This form already recorded a different vote action.",
    "CQ_INPUT": "The vote form is missing a valid reference.",
    "CQ_COMPLETE": "The service could not record the vote action with its authority.",
    "CQ_NOT_OPEN": "Voting on this Suggestion has not opened.",
    "CQ_VOTE_CLOSED": "This vote has closed, or a new vote has replaced the one this form was for.",
    "CQ_DUPLICATE": "You have already answered this vote. An answer is recorded once and cannot be changed.",
    "CQ_CHOICE": "Choose one of the answers offered.",
    "CQ_ABSTAIN_OFF": "Abstaining is not available for this vote.",
    "CQ_SAT_OUT": "You did not confirm that you were clear on this wording, so you sit out this vote.",
    "CQ_CONFLICTED": "You declared a conflict of interest on this Suggestion, so you cannot vote on it.",
    "CQ_PROBATION_VOTE": "Probationary members can discuss this Suggestion but cannot vote.",
}
# What the member can do next after a refused answer (the fourth of the five parts).
ANSWER_ACTIONS = {
    "CQ_VOTE_CLOSED": "Go back to the Topic to see where the vote stands. If a new vote has opened, you can answer it there.",
    "CQ_DUPLICATE": "Go back to the Topic to see your recorded answer.",
    "CQ_CHOICE": "Go back to the Topic, choose one answer and submit it again.",
}


def _binding(request, operation, org, circle, thread):
    session = salted_hmac(FORM_SALT, request.session.session_key or "").hexdigest()
    return [str(request.user.pk), session, operation, str(org), str(circle), str(thread or "")]


def issue_form(request, operation, org, circle, *, thread=None, office=None, version=None, confirmation=None, window=None,
               ballot=None, clarity_stamp=None, meeting=None, about=None):
    return signing.dumps({
        "binding": _binding(request, operation, org, circle, thread),
        "request": str(uuid4()), "thread": str(thread or uuid4()), "post": str(uuid4()),
        **({"version": str(version)} if version is not None else {}),
        **({"window": str(window)} if window is not None else {}),
        **({"ballot": str(ballot)} if ballot is not None else {}),
        **({"clarity_stamp": clarity_stamp} if clarity_stamp is not None else {}),
        **({"confirmation": confirmation} if confirmation is not None else {}),
        "office": str(office) if office is not None else None,
        **({"meeting": meeting} if meeting else {}),
        **({"about": [about["key"], about["version"], about["kind"]]} if about else {}),
    }, salt=FORM_SALT)


def _envelope(request, token, operation, org, circle, thread):
    try:
        data = signing.loads(token, salt=FORM_SALT)
        expected = _binding(request, operation, org, circle, thread)
        if data["binding"] != expected:
            if (operation == "INITIATE" and data.get("confirmation") and data["binding"][:3] == expected[:3]
                    and data["binding"][3:] != expected[3:]):
                raise discussion.DiscussionUnavailable()
            raise ValueError
        return data
    except (signing.BadSignature, KeyError, TypeError, ValueError):
        raise discussion.DiscussionRefused(code="form") from None


def _unavailable(request, org, *, refused_submission=False, outcome_uncertain=False):
    return render(request, "core/discussion_unavailable.html",
                  {"back_organisation": _back_organisation(request.user, org),
                   "refused_submission": refused_submission, "outcome_uncertain": outcome_uncertain}, status=404)


def refusal(request, code, context=None, entered=None, swept=False):
    """The page for a press in Discussion that was refused, or whose outcome is not known. It says why, what was
    recorded and what to do next. Where only the Board's Chair may act and the Board has no Chair who can, it names
    who acts instead, or says that nobody can (ruling XC3). ``entered`` is shown to the person again. ``swept`` means
    that some due work may be on the record already."""
    context = dict(context or {})
    if code == committee_refresh.CODE and not swept:
        # A single rolled-back act. Offer a read, never a resubmission.
        destination, label = _next_read(context, False)
        return render(request, "core/discussion_refusal.html", {
            "title": committee_refresh.TITLE,
            "why": committee_refresh.REASON,
            "effect": committee_refresh.EFFECT,
            "instruction": committee_refresh.NEXT,
            "next_url": destination, "action": label,
        }, status=409)
    match = request.resolver_match
    noun = "reply" if match and match.url_name == "discussion_reply" else "Topic"
    answer = bool(match and match.url_name == "discussion_answer")
    vote = match and (match.url_name in ("discussion_put_forward", "discussion_prepare", "discussion_confirm_clarity",
                                         "discussion_answer", "discussion_record_result")
                      or (match.url_name or "").startswith("discussion_clarity_"))
    if vote:
        noun = "answer" if answer else "vote action"
    edit = bool(match and match.url_name in ("discussion_edit_form", "discussion_edit"))
    title = "Your edit could not be saved." if edit else f"Your {noun} could not be recorded."
    if code == "unknown":
        title = "Your change could not be confirmed."
        status, why = 503, "The service could not confirm the outcome. The cause is unknown."
        effect = "A vote action may already be recorded." if vote else "A contribution may already be recorded."
        if answer:
            effect = "Your answer may already be recorded."
        if edit:
            effect = "A new version may already be recorded."
        if match and match.url_name == "discussion_start":
            action = (f"Check the {context.get('discussion_name') or 'Board discussion'} for your Topic "
                      "before trying the same submission again.")
        else:
            action = "Check the Topic before trying the same submission again."
    else:
        default = (409, "The vote service refused this action." if vote else "The discussion service refused this contribution.")
        status, why = REASONS.get(code, default)
        if vote:
            why = VOTE_REASONS.get(code, why)
            if code == "CQ_THREE" and context.get("governance_board"):
                from src.intevia.services import cq_reads
                from src.intevia.services.decision_words import BOARD_MINIMUM
                thread = (context.get("topic") or {}).get("thread_uuid")
                try:
                    ordinary = cq_reads.board_decision(thread) if thread else not context.get("election")
                    if ordinary:
                        why = BOARD_MINIMUM
                except DatabaseError:
                    why = "Too few people can vote under the rules for this decision."
            settings_preparation = False
            if code == "CQ_PREPARE_SUGGESTION" and (context.get("topic") or {}).get("thread_uuid"):
                from core import vote_words
                try:
                    found = vote_words.attached(context["topic"]["thread_uuid"])
                    settings_preparation = bool(found and found.get("kind") == "SETTINGS")
                except DatabaseError:
                    settings_preparation = True  # Do not claim an authority when its record could not be read.
            if code == "CQ_PREPARE_SUGGESTION" and settings_preparation:
                why = "The vote service refused this action."
            elif code == "CQ_PREPARE_SUGGESTION" and context.get("governance_board"):
                why = "Only the author or the current Board Chair can mark this Suggestion as prepared."
            if code in ("CQ_PREPARE_SUGGESTION", "CQ_CLARITY_OFFICE", "CQ_FINISH_OFFICE") and context.get("governance_board") and not settings_preparation:
                from core import election_pages
                part = election_pages.chairs_part(request.user, context["board_org"], context["board_circle"])
                if part and part["sentence"]:  # The Board has no Chair: the refusal names who can, or nobody.
                    only = {"CQ_PREPARE_SUGGESTION": "can mark this Suggestion as prepared", "CQ_CLARITY_OFFICE": "can take this action",
                            "CQ_FINISH_OFFICE": "can open this vote"}[code]
                    who = part["who"]
                    context["nobody_way"] = None if who else part["way"]  # The way on, beside the sentence (C1-2319).
                    if code == "CQ_PREPARE_SUGGESTION":
                        who = f"the author or {who}" if who else "the author"
                    why = f"Only {who} {only}. {part['sentence']}" if who else f"Nobody {only} now. {part['sentence']}"
        effect = "This request recorded no new vote action." if vote else "This request recorded no new contribution."
        action = None
        if answer:
            effect = "This request recorded no answer."
            action = ANSWER_ACTIONS.get(code, action)
        if edit:
            status, why = EDIT_REASONS.get(code, (status, why))
            effect = "This request recorded no new version."
            action = EDIT_ACTIONS.get(code, "Go back to the Topic to see the post as it stands.")
    if code in ("method", "csrf", "preview", "form"):
        title = "The form could not be submitted."
    if code == "DISC_POST_AUTHORITY" and context.get("reads_without_board_place") and not edit and not vote:
        why = "Only Board members can reply here." if noun == "reply" else "Only Board members can start a Topic here."
    elif code == "DISC_POST_AUTHORITY" and context.get("category") and not edit:
        why = "This category is open to you for reading."
        if noun == "Topic" and context["category"].get("functional_code") == "ANNOUNCEMENTS":
            office = "an Organisation" if context.get("members_discussion") else f"a {context.get('circle_word') or 'Board'}"
            why = f"Only {office} Coordinator can start an announcement here."
    if code in ("DISC_QUOTE", "DISC_POST_INPUT", "DISC_SUGGESTION_FORMAT", "office_type") and context.get("command") and not edit:
        action = "Correct the form below and submit it again."
        context["correctable"] = True
    if code == "CQ_VERSION" and vote and context.get("topic"):
        action = "Review the current wording before you respond again."
        context["wording_url"] = reverse("discussion_topic", args=(
            context["board_org"], context["board_circle"], context["topic"]["thread_uuid"])) + "#vote"
    if code == "office_type":
        action = "Submit the Topic below to keep the office link."
    if code == "DISC_POST_INPUT" and not edit:
        if match and match.url_name == "discussion_clarity_question":
            why = "Enter your question as plain text."
        elif noun == "reply":
            why = "Enter the text of your reply."
        elif context.get("office"):
            why = "Enter a title of 1 to 90 characters and the text of your Topic."

    if swept:
        # Capture O: refused after the due sweep began, when earlier due work may already be recorded.
        title = "Not all due work could be recorded."
        effect = "Some due work may already have been recorded before this stopped."
        action = "Reopen the Topic to check where the vote stands."
    if code == "csrf" and request.method == "POST" and match and match.url_name == "discussion_edit":
        route = match.kwargs
        context["edit_action_url"] = reverse("discussion_topic", args=(route["org"], route["circle"], route["thread"]))
    if match and match.url_name == "discussion_put_forward" and context.get("topic"):
        context["vote_action_url"] = _next_read(context, False)[0] + "#vote"
        if code == "unknown":
            why = "The cause is unknown."
        elif context.get("policy_vote_intent") == "adopt" and code in ("adoption_changed", "CQ_ATTACHMENT"):
            title = "The adoption could not be put to a vote."
            why = "The published wording or the law it would replace has changed."
            effect, action = "This request started no vote.", "Review the current Policy"
            context["vote_action_url"] = context.get("current_policy_url") or reverse(
                "organisation_laws", args=(match.kwargs["org"],))
        elif code in ("publication_claims", "publication_changed", "publication_old", "CQ_ATTACHMENT") and context.get("policy_vote_intent") == "publish":
            title, effect = "The publication could not be put to a vote.", "This request started no vote."
            if code == "publication_claims":
                why, action = "A named author still needs to declare their authorship of this version.", "Back to Topic"
            elif code == "CQ_ATTACHMENT":
                why, action = "The reviewed version is no longer ready to put to a vote.", "Review the version"
                context["review_again"] = context.get("publication_review_token")
            elif code == "publication_old":
                why, action = "This version is no longer available as the current draft.", "Back to Topic"
            else:
                why, action = "The version has changed since you reviewed it.", "Review the version"
        elif code == "publication_authority":
            why, action = "Putting this Policy to a vote is no longer available to you on this Topic.", "Back to Topic"
        elif code == "CQ_BODY":
            why = ("This Board cannot decide adoption of this Policy." if context.get("policy_vote_intent") == "adopt"
                   else "This Board cannot decide publication of this Policy.")
            action = "Back to Topic"
    policy_read_failed = (code == "unknown" and "policy_vote_intent" in context
                          and not context.get("policy_vote_writing"))
    if policy_read_failed:
        title, why = "The page could not be shown.", "The record could not be read just now."
        effect, action = "This request started no vote.", "Back to Topic" if context.get("topic") else None
    subject = "access"
    if edit and code in ("CQ_VOTE_LOCKED", "CQ_LOCKED", "CQ_WINDOW_LOCKED", "CQ_EDIT_DUE",
                         "CQ_CLOSED_LOCKED", "edit_wording_ended", "BOARD_SEAT_WORDS", "REVIEW_VOTE_WORDS",
                         "LAW_VOTE_WORDS", "VOTE_WORDS"):
        subject = "decision"
    if vote and code not in _PARTICIPATION:
        subject = "Policy" if context.get("policy_vote_intent") in ("adopt", "publish") else "decision"
    if code in ("unknown", "method", "csrf", "form", "preview", "edit_wording_unread"):
        subject = None
    uncertain = code == "unknown" or swept
    destination, label = _next_read(context, uncertain)
    context["in_card_topic"] = bool(context.get("topic"))
    instruction = None
    if code == "CQ_MEETING_ONLY":
        title = "No Board vote opened"
        if vote:
            instruction = "You can still discuss this here."
        else:  # A press on another page, which has no Topic to discuss it in.
            why, effect = VOTE_REASONS[code], "This request started no vote."
    if policy_read_failed and not context.get("topic"):
        destination, label = _next_read({}, False)
    elif context.get("review_again"):
        label = action or "Review the version"
        context["in_card_topic"] = False
    elif context.get("wording_url"):
        destination, label = context["wording_url"], "Review current wording"
        instruction = action
    elif context.get("correctable"):
        destination = "#discussion-form"
        label = "Review the Topic" if code == "office_type" else "Correct the form"
        instruction = action if code == "office_type" else None
        context["in_card_topic"] = False
    elif uncertain:
        if context.get("vote_action_url"):
            destination = context["vote_action_url"]
        if action == "Back to Topic":
            label = action
        else:
            instruction = action
    elif context.get("edit_action_url"):
        destination, label = context["edit_action_url"], action
    elif context.get("vote_action_url") and action and action != "Review the version":
        destination, label = context["vote_action_url"], action
        context["in_card_topic"] = label != "Review the current Policy"
    elif action and action != "Review the version" and context.get("topic"):
        instruction = action
    if code == "CQ_FIRST_BUSINESS":
        from core import first_business
        title, instruction = "This motion waits for the Board's first vote", "You can still discuss it here."
        found = context.get("board_org") and first_business.link(context["board_org"])
        if found:
            destination, label = found
    org, circle = context.get("board_org"), context.get("board_circle")
    context["in_card_board"] = bool(org and (circle or context.get("members_discussion")) and not context.get("review_again")
                                    and destination == reverse("board_discussion", args=(org, circle)))
    context["neutral_return"] = destination == reverse("f0-organisation")
    if code == "DISC_SUGGESTION_FORMAT" and entered:
        entered["grammar"] = discussion_editor.PLAIN
    context.update(title=title, why=why, effect=effect, action=label, next_url=destination,
                   instruction=instruction, entered=entered or {},
                   help_text=None if context.get("due_contact") else reader_help(request, subject, context))
    response = render(request, "core/discussion_refusal.html", context, status=status)
    if code == "method":
        response["Allow"] = "POST"
    return response


def _board_listing(credential, org, circle, *, governance_only=False):
    return discussion.board_categories(credential=credential, organism_uuid=org, circle_uuid=circle,
                                       governance_only=governance_only)


def office_start_url(credential, org, circle, pin):
    """Offer the office action when at least one current Board category admits START."""
    try:
        categories = _board_listing(credential, org, circle, governance_only=True)["categories"]
    except discussion.DiscussionUnavailable:
        return None
    allowed = [row for row in categories if row["can_start_topic"]]
    if not allowed:
        return None
    preferred = next((row for row in allowed if row["functional_code"] == "DISCUSSION"), allowed[0])
    url = reverse("discussion_start_form", args=(org, circle))
    return f"{url}?category={preferred['category_uuid']}&office={pin}"


def _category_audience(row, board):
    if row["access_level"] == "COORDINATORS":
        # The Board's office here is whoever acts for the Board (board_leader), not its Coordinator's seat.
        return ("Only the Board's Chair can read this or, where there is no Chair, whoever stands in." if board else
                "Only current Circle Coordinators can read this.")
    if row["access_level"] == "PROBATIONARY" and row["probation_open"]:
        return ("Members of this organisation, including probationary members, can read this." if board else
                "Circle members and probationary members of this organisation can read this.")
    return ("Members of this organisation who are not probationary can read this." if board else
            "Members of this Circle who are not probationary can read this.")


def _start_context(request, org, circle, category_id, office_id, allow_prior=False):
    listing = _board_listing(request.user, org, circle)
    categories = listing["categories"]
    selected = next((row for row in categories if str(row["category_uuid"]) == category_id), None)
    if category_id and selected is None:
        raise discussion.DiscussionUnavailable()
    try:
        pin = UUID(office_id) if office_id else None
    except ValueError:
        raise discussion.DiscussionUnavailable() from None
    try:
        directory = member_navigation.member_navigation(credential=request.user, organism_uuid=org, circle_uuid=circle,
                                                        office_pin=pin if allow_prior else None,
                                                        include_offices=pin is not None)
    except member_navigation.NavigationUnavailable:
        directory = {"board_offices": [], "organisation": None, "circles": []}
    office = next((row for row in directory["board_offices"] if str(row["office_definition_uuid"]) == office_id), None)
    if office_id and not office:
        # Only a released family destination admits an older pin to the service.
        # The service recognises an identical receipt or refuses a new stale START.
        if not allow_prior or not directory.get("linked_office"):
            raise discussion.DiscussionUnavailable()
        office = {"office_definition_uuid": pin, "label": directory["linked_office"]["label"]}
    words = discussion_words(listing["circle_kind"])
    allowed = [row for row in categories if row["can_start_topic"]]
    for row in allowed:
        if circle is None:
            if row["access_level"] == "COORDINATORS":
                row["audience_words"] = "Only Organisation Coordinators can read this."
            elif row["access_level"] == "PROBATIONARY" and row["probation_open"]:
                row["audience_words"] = "All members can read this, including members on probation."
            else:
                row["audience_words"] = "Members of this organisation can read this, except those on probation."
        else:
            row["audience_words"] = _category_audience(row, words["governance_board"])
    if not category_id and allowed:
        selected = next((row for row in allowed if row["functional_code"] == "DISCUSSION"), allowed[0])
    if office_id and not words["governance_board"]:
        # An office's Topic belongs to the Board's discussion.
        raise discussion.DiscussionUnavailable()
    return {
        **words,
        "board_org": org, "board_circle": circle, "organisation": directory["organisation"],
        "circle": next((row for row in directory["circles"] if row["circle_uuid"] == circle), None),
        # A Suggestion leads to a vote, and votes are the Board's alone for now.
        "category": selected, "office": office,
        "types": [(value, label) for value, label in TOPIC_TYPES.items()
                  if words["governance_board"] or value != "SUGGESTION"],
        "reads_without_board_place": listing["reads_without_board_place"],
        "categories": allowed,
    }


def _start_gate(context):
    selected = context["category"]
    if (selected and not selected["can_start_topic"]) or not context["categories"]:
        code = "DISC_CATEGORY_RETIRED" if selected and selected["retired"] else "DISC_POST_AUTHORITY"
        raise discussion.DiscussionRefused(code=code)


@personal_response
@login_required(login_url="login")
@require_safe
def start_form(request, org, circle):
    """Offer the signed form only for a released category and office."""
    context = None
    try:
        context = _start_context(request, org, circle, request.GET.get("category"), request.GET.get("office"))
        _start_gate(context)
        if "announcement" in request.GET:
            from core.announcements import source
            if (not context["governance_board"] or context["office"] or "meeting" in request.GET
                    or not context["category"] or context["category"]["functional_code"] != "DISCUSSION"):
                raise Http404
            item = source(request.GET["announcement"])
            context["announcement_url"] = request.build_absolute_uri(reverse("news_detail", args=[item.reference]))
            context["entered"] = {"type": "TOPIC", "title": ("Discuss: " + item.title)[:90]}
            context["types"] = [("TOPIC", TOPIC_TYPES["TOPIC"])]
            context["categories"] = [context["category"]]
        meeting = None
        if "meeting" in request.GET:
            if circle is None:
                raise Http404
            from core.board_meeting_pages import meeting_return
            meeting, context["meeting_return_url"] = meeting_return(request, org, circle, request.GET["meeting"])
        subjects = [name for name in ("document", *topic_subjects.OBJECTS) if name in request.GET]
        if subjects:
            name = subjects[0]
            if (len(subjects) != 1 or len(request.GET.getlist(name)) != 1 or context["office"]
                    or meeting or "announcement" in request.GET):
                raise Http404
            kind = topic_subjects.DOCUMENT if name == "document" else name
            context["about"] = topic_subjects.chosen(request.user, org, circle, request.GET[name], request.GET.get("version"), kind)
    except (Http404, discussion.DiscussionUnavailable, member_navigation.NavigationUnavailable):
        return _unavailable(request, org)
    except discussion.DiscussionRefused as exc:
        return refusal(request, exc.code, context)
    office = context["office"]
    context["command"] = issue_form(request, "start", org, circle,
                                    office=office["office_definition_uuid"] if office else None, meeting=meeting,
                                    about=context.get("about"))
    if meeting and not office:
        context["entered"] = {"type": "SUGGESTION"}
    if request.GET.get("title") and not context.get("announcement_url"):
        # A page that sends a person here may suggest the title. It is a suggestion: the person can change it.
        context.setdefault("entered", {})["title"] = request.GET["title"][:90]
    return render(request, "core/discussion_start.html", dict(context, library_org=org))


def reply_gate(context):
    if context["topic"]["closed"]:
        return "DISC_CLOSED"
    if context["category"]["retired"]:
        return "DISC_CATEGORY_RETIRED"
    if not context["category"]["can_reply"]:
        return "DISC_POST_AUTHORITY"
    return None


def _one(data, name, default=None):
    values = data.getlist(name)
    if len(values) == 1:
        return values[0]
    if not values and default is not None:
        return default
    raise discussion.DiscussionRefused(code="form")


def _dispatch(request, org, circle, thread, data, context):
    """Recheck the target and write while the service's organisation lock is held."""
    if thread:
        _, released = _read_page(request.user, org, circle, thread)
        context.update(released)
    operation = "reply" if thread else "start"
    token = _envelope(request, _one(data, "command"), operation, org, circle, thread)
    args = dict(credential=request.user, organism_uuid=org, circle_uuid=circle,
                thread_uuid=UUID(token["thread"]), post_uuid=UUID(token["post"]),
                request_uuid=UUID(token["request"]))
    if thread:
        context["command"] = _one(data, "command")
        denied = reply_gate(context)
        if denied:
            raise discussion.DiscussionRefused(code=denied)
        args.update(markdown=discussion_editor.source(data, request.FILES), grammar=discussion_editor.grammar(data))
        if not args["markdown"].strip():
            raise discussion.DiscussionRefused(code="DISC_POST_INPUT")
        quote = _one(data, "quote", "")
        try:
            version = UUID(quote) if quote else None
        except ValueError:
            raise discussion.DiscussionRefused(code="DISC_QUOTE") from None
        return discussion_posts.reply(**args, category_uuid=context["category"]["category_uuid"],
                                      quote_version=version)

    category = _one(data, "category")
    if not category:
        raise discussion.DiscussionRefused(code="form")
    selected_office = _one(data, "office", "")
    if token["office"] and selected_office and selected_office != token["office"]:
        raise discussion.DiscussionRefused(code="form")
    office_id = token["office"] or selected_office
    context.update(_start_context(request, org, circle, category, office_id, True))
    _start_gate(context)
    context["command"] = _one(data, "command")
    if token.get("meeting"):
        # The signed form supplies only the meeting identity, never an address.
        context["return_meeting"] = token["meeting"]
        from core.board_meeting_pages import meeting_return
        try:
            _, context["meeting_return_url"] = meeting_return(request, org, circle, token["meeting"])
        except Http404:
            context["meeting_return_url"] = reverse("board_meeting", args=(org, UUID(token["meeting"]))) + "?tab=business"
    if token.get("about"):
        context["about"] = topic_subjects.chosen(request.user, org, circle, *token["about"])
        # Keep the same draft location on a correction.
        request._draft_document = context["about"]
    topic_type = _one(data, "type")
    if office_id and topic_type != "TOPIC":
        raise discussion.DiscussionRefused(code="office_type")
    if topic_type == "SUGGESTION" and not context.get("governance_board", True):
        # The form never offers it: a Suggestion outside the Board's discussion.
        log.warning("Topic refused. A Suggestion was sent to a discussion that is not the Board's.")
        raise discussion.DiscussionRefused(code="form")
    args.update(markdown=discussion_editor.source(data, request.FILES), grammar=discussion_editor.grammar(data))
    if topic_type == "SUGGESTION":
        # Typed, paired and divided Suggestions have separate word records without a grammar.
        # A no-script submission uses the visible literal box; a visual formatted submission must
        # be reviewed in plain mode rather than being silently reinterpreted.
        if args["grammar"] == discussion_editor.MARKDOWN and "markdown__encoding" in data:
            raise discussion.DiscussionRefused(code="DISC_SUGGESTION_FORMAT")
        args["grammar"] = discussion_editor.PLAIN
    if not args["markdown"].strip():
        raise discussion.DiscussionRefused(code="DISC_POST_INPUT")
    receipt = discussion_posts.start_topic(
        **args, category_uuid=context["category"]["category_uuid"], title=_one(data, "title"),
        topic_type=topic_type, office_definition_uuid=UUID(office_id) if office_id else None,
    )
    if topic_type == "SUGGESTION" and getattr(request, "demonstration_key", None):
        from core.demo_steps import remember_words
        remember_words(request, receipt)
    if context.get("about"):
        topic_subjects.keep(receipt["thread"], context["about"])
    return receipt


@personal_response
@login_required(login_url="login")
def submit(request, org, circle, thread=None):
    """Dispatch a genuine form once using its original command and record identities."""
    data = request.POST if request.method == "POST" else None
    if data is None:
        return refusal(request, "method")
    if is_prefetch(request) or any("prerender" in request.headers.get(k, "").lower()
                                   for k in ("Purpose", "Sec-Purpose")):
        return refusal(request, "preview")
    context = {}
    entered = {key: data.get(key, "") for key in ("title", "type", "quote")} | discussion_editor.recovery(data, request.FILES)
    try:
        try:
            with atomic():
                receipt = _dispatch(request, org, circle, thread, data, context)
        except IntegrityError as exc:
            discussion.translate_refusal(exc)
    except (discussion.DiscussionUnavailable, member_navigation.NavigationUnavailable):
        return _unavailable(request, org, refused_submission=True)
    except discussion.DiscussionRefused as exc:
        if exc.code == "DISC_UNAVAILABLE":
            return _unavailable(request, org, refused_submission=True)
        return refusal(request, exc.code, context, entered)
    except DatabaseError:
        return refusal(request, "unknown", context, entered)
    url = reverse("discussion_topic", args=(org, circle, receipt["thread"]))
    if context.get("return_meeting"):
        url += "?meeting=" + context["return_meeting"]
    about = context.get("about")
    if thread is None and about and about["kind"] == "project" and about["url"].endswith("?tab=discussion"):
        url = about["url"]
        response = HttpResponseRedirect(url)
    else:
        response = HttpResponseRedirect(f"{url}#post-{receipt['post']}")
    response.status_code = 303
    response._draft_saved = True
    return response


@personal_response
@login_required(login_url="login")
@require_POST
def hide_member_post(request, org, thread, post):
    try:
        command = _envelope(request, _one(request.POST, "command"), "hide:" + str(post), org, None, thread)
        reason = _one(request.POST, "reason").strip()
        with atomic():
            _, context = _read_page(request.user, org, None, thread)
            target = next((row for row in context["posts"] if row.get("post_uuid") == post), None)
            if not context["category"].get("can_moderate") or not target or target["hidden"]:
                raise discussion.DiscussionUnavailable()
            if str(target["version_uuid"]) != command["version"]:
                raise discussion.DiscussionUnavailable()
            scope = dict(credential=request.user, organism_uuid=org, thread_uuid=thread,
                         category_uuid=context["category"]["category_uuid"])
            if target["post_number"] == 1 and not context["topic"]["closed"]:
                discussion_posts.moderate_thread(**scope, operation="CLOSE",
                                                 request_uuid=uuid5(UUID(command["request"]), "close"))
            discussion_posts.set_post_hidden(**scope, post_uuid=post, hidden=True, as_coordinator=True,
                                             request_uuid=UUID(command["request"]), reason=reason)
    except (discussion.DiscussionRefused, discussion.DiscussionUnavailable):
        return _unavailable(request, org, refused_submission=True)
    response = HttpResponseRedirect(reverse("discussion_topic", args=(org, None, thread)))
    response.status_code = 303
    return response
