from django import forms
from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.db import DatabaseError
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from core import meeting_rules as rules, models, support_look, voting_rules
from core.cache import personal_response
from src.intevia.services.person_names import board_names

LABELS = {
    "quorum": "Enough trustees",
    "majority": "The majority",
    "lead": "Who leads",
    "casting": "An equal vote",
    "format": "How the Board may meet",
    "notice": "Notice",
    "duration": "How long",
    "abstention": "Abstaining",
}
ROUNDING = (("UP", "Up"), ("DOWN", "Down"), ("NEAREST", "Nearest"))
CHANGED = "Nothing was changed."


def _words(line, value):
    if value is None:
        return "INTEVIA cannot read this rule with certainty."
    if line == "quorum":
        if value.get("share"):
            return voting_rules.take_part_words({**value, **value["share"]}, "trustees")
        if value.get("third"):
            return "At least one third of the trustees, rounded up to a whole person."
        if value["quorum_form"] == "NO_FLOOR":
            return "No separate minimum for taking part."
        if value["quorum_form"] == "ABSOLUTE":
            return f"At least {value['quorum_value']} trustees."
        if value["quorum_form"] == "MAJORITY":
            return "More than half of all the trustees."
        return f"At least {value['quorum_value']}% of all the trustees."
    if line == "majority":
        return voting_rules.rule_words("carried", value, "trustees") + "."
    if line == "lead":
        words = {
            "CHAIR": "The Chair leads, with no substitute named.",
            "VICE": "The Chair leads, or the Vice Chair in the Chair's absence.",
            "CHOICE": "The Chair leads, or the trustees present choose one of themselves.",
            "VICE_CHOICE": "The Chair leads, then the Vice Chair, then a trustee chosen by those present.",
            "OFFICES": "The Chair leads, then the Vice Chair, the Secretary, the Treasurer, then a trustee chosen by those present.",
        }[value["order"]]
        if value["minutes"]:
            words = words.removesuffix(".") + f"; the substitute waits {value['minutes']} minutes from the scheduled start."
        return words
    if line == "casting":
        holder = value["holder"]
        if holder == "NONE":
            return "Nobody has a casting vote."
        who = "The Chair" if holder == "CHAIR" else "The person leading the meeting"
        meaning = value.get("meaning")
        if meaning == "ONE_VOTE_DECIDES":
            return who + " has one vote that decides an equal vote, not a second vote."
        if meaning == "ONLY_IF_NOT_ANSWERED":
            return who + " has a casting vote only if they have not already voted."
        return who + " has a casting vote."
    if line == "duration":
        return f"Up to {value['hours']} hours."
    if line == "abstention":
        return "Trustees may abstain." if value else "Trustees may not abstain."
    return value


def _rounding_choices(rule):
    if not rule["unclear"] or rule["evidence"]["source"].get("unmapped"):
        return []
    clauses = rule["evidence"]["source"]["clauses"]
    return [(way, label) for way, label in ROUNDING
            if (rules.read(clauses, way)["quorum"]["value"] or {}).get("share")]


def _history(board, current):
    records = list(models.MeetingRule.objects.filter(board=board)
                   .select_related("meetingagreement").order_by("pk"))
    names = board_names(
        (person for row in records for person in
         (row.coordinator_id, getattr(getattr(row, "meetingagreement", None), "trustee_id", None))),
        organisation=board.parent_organism_id)
    entries = []
    for row in records:
        active = current[row.line]["confirmation"]
        note = "" if active and active.pk == row.pk else "Earlier reading"
        sentences = []
        if row.minute:
            sentences.append(f"Minute: {row.minute} ({row.minute_on:%d %B %Y})")
        entries.append(dict(at=row.recorded, strong=f"{LABELS[row.line]} — confirmed by {names.get(row.coordinator_id) or 'Member'}",
                            sentences=sentences, note=note))
        agreement = getattr(row, "meetingagreement", None)
        if agreement:
            entries.append(dict(at=agreement.recorded, strong=f"{LABELS[row.line]} — agreed by {names.get(agreement.trustee_id) or 'Member'}",
                                note=note))
    return names, sorted(entries, key=lambda entry: entry["at"], reverse=True)


def _rows(current, rights, me, names, retained):
    rows = []
    for line, label in LABELS.items():
        rule = current[line]
        source = rule["evidence"]["source"]
        clauses = {clause["id"]: clause for clause in source["clauses"]}
        confirmation, agreement = rule["confirmation"], rule["agreement"]
        choices = _rounding_choices(rule) if line == "quorum" else []
        action = ""
        if source.get("unmapped"):
            step = "The constitution copy needs to be checked first."
        elif agreement:
            step = "Both checks are recorded."
        elif confirmation:
            if confirmation.coordinator_id == me.pk:
                step = "A different trustee must agree."
            elif not rights["trustee"]:
                step = "Only a trustee can agree."
            else:
                step = "Read the rule and the clause before you agree."
                action = "agree"
        elif not rights["coordinator"]:
            step = "The Organisation Coordinator must confirm this rule first."
        elif choices:
            step = "Choose how to round the share before you confirm."
            action = "preview"
        else:
            step = "Read the rule and the clause before you confirm."
            action = "confirm"
        selected = retained if retained.get("line") == line else {}
        rows.append(dict(
            line=line, label=label, words=_words(line, rule["value"]), usual=rule["usual"],
            unclear=rule["unclear"], warning=rule.get("warning"),
            clauses=[clauses[k] for k in dict.fromkeys(c["clause"] for c in rule["citations"])],
            unread=[clauses[k] for k in rule["unread"]], mark=rule["mark"],
            confirmed=names.get(confirmation.coordinator_id) or "Member" if confirmation else "",
            agreed=names.get(agreement.trustee_id) or "Member" if agreement else "",
            receipt=confirmation, agreement=agreement, step=step, action=action,
            settled=bool(agreement) and not rule["blocked"], choices=choices,
            rounding=rule["evidence"]["rounding"], selected=selected,
        ))
    return rows


def _missing(request):
    return render(request, "core/organisation_unavailable.html", status=404)


@personal_response
def page(request, org):
    if not getattr(settings, "INTEVIA_BOARD_MEETINGS", False):
        return _missing(request)
    return _page(request, org)


@login_required(login_url="login")
@require_http_methods(["GET", "HEAD", "POST"])
def _page(request, org):
    me = getattr(request, "intevia_identity", None)
    owner = models.LivingOrganism.objects.filter(organism_id=org).first()
    if owner is None or me is None:
        return _missing(request)
    try:
        board, rights = rules.board_for(owner, me)
        current = rules.overview(owner, me)
    except (rules.Refused, models.Circle.DoesNotExist):
        return _missing(request)

    refusal = ""
    retained = {}
    if request.method == "POST":
        line = request.POST.get("line", "")
        action = request.POST.get("action", "")
        rounding = request.POST.get("rounding") or None
        retained = dict(line=line, minute=request.POST.get("minute", ""),
                        minute_on=request.POST.get("minute_on", ""), rounding=rounding)
        try:
            if line not in LABELS or (rounding and line != "quorum") or (rounding and rounding not in dict(ROUNDING)):
                raise rules.Refused("Check the rule and the rounding answer.")
            mark = request.POST.get("mark", "")
            if action == "preview" and rights["coordinator"]:
                if line != "quorum" or mark != current[line]["mark"] or current[line]["confirmation"]:
                    raise rules.Refused("The rule has changed.")
                if rounding not in dict(_rounding_choices(current[line])):
                    raise rules.Refused("Choose how to round the share.")
                current = rules.overview(owner, me, rounding=rounding)
            elif action == "confirm":
                shown = rules.overview(owner, me, rounding=rounding)[line]
                if shown["confirmation"] or (line == "quorum" and _rounding_choices(shown)):
                    raise rules.Refused("Read the current rule and check its rounding.")
                minute_on = forms.DateField(required=False, input_formats=["%Y-%m-%d"]).clean(retained["minute_on"])
                rules.confirm(owner, me, line, mark, minute=retained["minute"],
                              minute_on=minute_on, rounding=rounding)
                return redirect("board_meeting_rules", org=org)
            elif action == "agree" and not rounding:
                rules.agree(owner, me, line, mark)
                return redirect("board_meeting_rules", org=org)
            else:
                raise rules.Refused("This check cannot be made.")
        except rules.Refused as exc:
            refusal = str(exc)
        except forms.ValidationError:
            refusal = "Give the date of the existing minute."
        except DatabaseError:
            refusal = "The check could not be recorded."
        if refusal:
            try:
                board, rights = rules.board_for(owner, me)
                current = rules.overview(owner, me)
            except (rules.Refused, models.Circle.DoesNotExist):
                return _missing(request)

    names, history = _history(board, current)
    organisation = support_look.organisation_name(owner)
    return render(request, "core/meeting_rules.html", dict(
        has_copy=bool(current["quorum"]["evidence"]["source"].get("reading")),
        library_org=org, heading="Your Board's meeting rules",
        organisation_name=organisation,
        crumbs=[(organisation, reverse("organisation_home", args=[org]))],
        parent=organisation, parent_url=reverse("organisation_home", args=[org]),
        rows=_rows(current, rights, me, names, retained), history=history,
        refusal=refusal, consequence=CHANGED, retained=retained,
    ), status=409 if refusal else 200)
