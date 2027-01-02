"""The Clarity page belongs to an admitted Board Topic."""

from math import ceil

from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.http import require_safe

from core import discussion_forms, discussion_pages, discussion_vote
from core.cache import personal_response
from src.intevia.services import board_clarity, cq_reads, discussion


def _days(number):
    return f"{number} day{'' if number == 1 else 's'}"


def _remaining(end, now):
    return _days(ceil((end - now).total_seconds() / 86400))


def _questions(record, posts, topic):
    """A question marker is not permission to read a hidden or missing reply."""
    visible = {str(p["post_uuid"]): p for p in posts if p.get("post_uuid") and not p.get("hidden")
               and p.get("markdown") and not p.get("care_guidance")}
    for question in record.get("groups", {}).get("questions", []):
        key = str(question.pop("post", ""))
        if key in visible:
            question.update(text=visible[key]["markdown"], grammar=visible[key].get("grammar", "plain"), url=topic + "#post-" + key)


def _period(vote, record):
    now, deadline, response = vote["read_at"], vote["deadline"], vote["response_deadline"]
    ended = now >= deadline
    period = "Extension" if record["extended"] else "First period"
    record["title"] = period + (" ended" if ended else "")
    if now >= response:
        record.update(clock="Chair’s response period ended " + discussion_vote._utc(response), due=True)
        return
    until = response if ended else deadline
    label = "Chair to respond by" if ended else "Ends"
    record["clock"] = f"{_remaining(until, now)} left · {label} {discussion_vote._utc(until)}"
    record["duration"] = _days(record["days"])
    if not record["counts"]:
        return
    record["minimum"] = f"At least {record['needed']} of the {record['total']} trustees must be clear."
    record["once"] = ("Clarity has been extended once. It cannot be extended again." if record["extended"]
                      else "Clarity can be extended once.")
    if record["asked"]:
        record["lead"] = ("The vote is waiting for an answer to a question." if record["asked"] == 1
                          else "The vote is waiting for answers to open questions.")
        if record["asked"] == 1 and record["named"]:
            name = record["groups"]["questions"][0]["name"]
            record["lead"] = f"The vote is waiting for an answer to {name}’s question."
    steps = record.get("office_steps", ())
    if not ended:
        record["live"] = True
        if "PROCEED" not in steps:
            return
    if "PROCEED" in steps and record["asked"]:
        record["lead"] = "The Chair can now open the vote with the question on record." if record["asked"] == 1 else (
            "The Chair can now open the vote with the questions on record.")
    choices = {"PROCEED": "open the vote", "EXTEND": f"extend Clarity by {record['duration']}",
               "CLOSE": "close the Suggestion without a vote"}
    actions = [choices[k] for k in steps]
    if actions:
        label = "the Chair" if record["office_held"] else "the person acting for the Chair"
        what = ", ".join(actions[:-1]) + " or " + actions[-1] if len(actions) > 1 else actions[0]
        record["next"] = f"By {discussion_vote._utc(response)}, {label} can {what}."
    if ended and (record["asked"] or record["clear"] < record["needed"] or record["total"] < 3):
        record["timeout"] = "If the Chair does nothing by the deadline, the Suggestion ends without a vote."


def _ending(vote, record):
    ended = record["ended"]
    opened = bool(vote.get("ballot_uuid")) or vote["phase"] == "VOTING"
    live = vote["phase"] == "VOTING" and vote["deadline"] and vote["read_at"] < vote["deadline"]
    record.update(title=("Voting open" if live else "Voting ended") if opened else "No vote opened",
                  clock="Clarity ended " + discussion_vote._utc(ended), settled=True,
                  go_vote=live, no_vote=not opened)
    if vote["phase"] == "WITHDRAWN":
        record["lead"] = "The author withdrew the Suggestion."
    elif vote["phase"] == "CLOSED":
        record["lead"] = "The Suggestion was closed without a vote."
    elif not opened:
        record["lead"] = cq_reads.no_ballot_label(vote.get("outcome"), board=True)
    if not record["counts"]:
        return
    total, clear = record["total"], record["clear"]
    verb = "was" if clear == 1 else "were"
    if opened:
        if clear == total:
            record["lead"] = f"All {total} trustees are clear."
        else:
            record["lead"] = f"{clear} of the {total} trustees {verb} clear when the vote opened."
        if ended < record["end_time"]:
            left = _remaining(record["end_time"], ended)
            record["minimum"] = f"The vote opened straight away, with {left} of Clarity left."
    elif vote.get("outcome") == "NO_DECISION_CLARITY_THRESHOLD":
        period = "extension" if record["extended"] else "first period"
        record["lead"] = f"Only {clear} of the {total} trustees {verb} clear when the {period} ended."
        record["minimum"] = f"At least {record['needed']} needed to be clear."
    if record["asked"] == 1 and record["named"]:
        name = record["groups"]["questions"][0]["name"]
        record["kept"] = f"The record keeps {name}’s question."
    elif record["asked"]:
        record["kept"] = "The record keeps the question." if record["asked"] == 1 else "The record keeps the questions."


def _effects(record):
    total, clear, needed = record["total"], record["clear"], record["needed"]
    threshold = (f"at least {needed} of the {total} trustees are clear" if record.get("chosen")
                 else "more than half of all trustees are clear")
    record["condition"] = f"If a question is still open after that, the Chair can open the vote only if {threshold}."
    if clear == total:
        record["can_vote"] = f"All {total} trustees can vote."
    else:
        record["can_vote"] = (f"Only the {clear} trustees who are clear can vote." if clear != 1
                              else "Only the one trustee who is clear can vote.")
        record["sit_out"] = f"Everyone else will sit out, but all {total} trustees will still count."
        if record["asked"]:
            what = "the question" if record["asked"] == 1 else "the questions"
            groups = record.get("groups")
            if groups and record["asked"] == 1:
                name = groups["questions"][0]["name"]
                what = f"{name}’s question"
                silent = len(groups["silent"])
                if not groups["excluded"] and not groups["earlier"]:
                    who = name
                    if silent:
                        noun = "trustee" if silent == 1 else "trustees"
                        who += f" and the {silent} {noun} who said nothing"
                    record["sit_out"] = f"{who} will sit out, but all {total} trustees will still count."
            record["keep"] = f"The record will keep {what} and name everyone who sits out."


def _steps(request, org, circle, thread, vote, record):
    here = reverse("discussion_clarity", args=(org, circle, thread))
    allowed = [k for k in board_clarity.STEPS if k in vote.get("clarity_actions", ())]
    if not record.get("outside") and (allowed or record.get("office_steps")):
        _effects(record)
    if not allowed:
        return []
    record.pop("next", None)
    preview = request.method == "GET" and request.GET.get("clarity") == "close"
    if preview and ("CLOSE" not in allowed or request.GET.get("state") != record["stamp"]):
        record["changed"] = True
        preview = False
    steps = []
    labels = {"PROCEED": "Open the vote", "EXTEND": "Extend Clarity by " + record["duration"],
              "CLOSE": "Close without a vote"}
    for operation in allowed:
        close = operation == "CLOSE"
        if preview and not close:
            continue
        item = {"operation": operation, "label": labels[operation],
                "variant": "danger" if close else "secondary" if steps else "primary"}
        if close and not preview:
            item["href"] = here + "?clarity=close&state=" + record["stamp"] + "#clarity-confirmation"
        else:
            if close:
                item["cancel"] = here
            item["url"] = reverse("discussion_clarity_" + operation.lower(), args=(org, circle, thread))
            item["token"] = discussion_forms.issue_form(
                request, operation, org, circle, thread=thread, window=vote["clarity_window"],
                version=vote["clarity_version"], confirmation=operation if close else None,
                clarity_stamp=record["stamp"])
        steps.append(item)
    return steps


def _admitted(request, org, circle, thread):
    _, context = discussion_pages._read_page(request.user, org, circle, thread)
    independent = context.get("independent")
    visible = independent["phase"] if independent else not context.get("division")
    if (not context["governance_board"] or context["topic"]["topic_type"] != "SUGGESTION" or not visible
            or (context.get("instrument") or {}).get("reason")):
        raise discussion.DiscussionUnavailable()
    from core import meeting_history
    history = meeting_history.read(credential=request.user, organism_uuid=org, circle_uuid=circle,
                                   thread_uuid=thread)
    if history:
        return dict(meeting_record=history, record={}, topic_title=context["topic"]["title"],
                    topic_url=reverse("discussion_topic", args=(org, circle, thread)))
    vote, record = board_clarity.read(request.user, org, circle, thread, context["posts"])
    topic = reverse("discussion_topic", args=(org, circle, thread))
    _questions(record, context["posts"], topic)
    record["office_held"] = any(entry["chair"] for group in record.get("groups", {}).values() for entry in group)
    steps = []
    if vote["phase"] == "CLARITY":
        _period(vote, record)
        if (vote.get("outside_answer") or {}).get("answer") == "NO":
            from core import outside_meeting
            record.update(outside=outside_meeting.describe(**vote["outside_answer"]),
                          outside_url=outside_meeting.link(org), lead=None, minimum=None)
        steps = _steps(request, org, circle, thread, vote, record)
    else:
        _ending(vote, record)
        if vote.get("outcome") == "NO_DECISION_MEETING_ONLY":
            record["meeting_only"] = True
    if request.method == "GET" and request.GET.get("clarity") == "close" and not steps:
        record["changed"] = True
    return {"steps": steps, "topic_url": topic + "#vote", "topic_title": context["topic"]["title"], "record": record,
            "organisation": context.get("organisation"), "library_org": org,
            "wording_grammar": vote.get("grammar", "plain"),
            "wording": vote.get("markdown") if not context.get("pair") and not vote.get("independent_purpose") else None}


@personal_response
@login_required(login_url="login")
@require_safe
def page(request, org, circle, thread):
    return show(request, org, circle, thread)


@transaction.atomic
def show(request, org, circle, thread, *, changed=False):
    try:
        context = _admitted(request, org, circle, thread)
    except discussion.DiscussionUnavailable:
        return render(request, "core/discussion_unavailable.html",
                      {"back_organisation": discussion_pages._back_organisation(request.user, org)}, status=404)
    record = context["record"]
    if changed or record.get("changed"):
        record["problem"] = ("The time for this step has ended, so nothing changed." if record.get("due")
                             else "Clarity has changed, so this step was not taken.")
    return render(request, "core/board_clarity.html", context, status=409 if record.get("problem") else 200)
